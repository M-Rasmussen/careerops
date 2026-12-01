"""Stage 2C.6B.1: selecting the exact resume / cover-letter versions a Preparing application will use.
Synthetic documents and applications, test database only. Database-level rules (kind/ownership FKs and triggers) are
covered in test_document_library.py; these test the API and service behaviour."""

import hashlib
import threading
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationDocumentSelection, Document, DocumentFile, DocumentVersion, Job
from app.services import application_documents as service
from app.services.documents import DocumentNotFoundError
from tests.test_document_library import doc, draft, file, version
from tests.test_document_versions import V2, add
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, URL, up


def new_draft(client: TestClient, company: str = "Example Co") -> str:
    job = client.post("/api/jobs", json={"company": company, "title": "Engineer"}).json()
    return client.post(f"/api/jobs/{job['id']}/application-draft").json()["application"]["id"]


def pick(client: TestClient, app_id: str, kind: str, version_id: str, **headers: str) -> Any:
    return client.put(f"/api/applications/{app_id}/documents/selection/{kind}", json={"version_id": version_id}, headers=headers)


def selected(client: TestClient, app_id: str) -> dict[str, str]:
    return {s["kind"]: s["version"]["id"] for s in client.get(f"/api/applications/{app_id}/documents").json()["selections"]}


def test_selecting_library_versions_pins_them(client: TestClient) -> None:
    app_id = new_draft(client)
    before = (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json())
    resume = up(client, PDF_BYTES, title="Resume").json()
    letter = up(client, DOCX_BYTES, kind="cover_letter", title="Letter").json()
    r = pick(client, app_id, "resume", resume["latest_version"]["id"])
    assert r.status_code == 200, r.text
    assert pick(client, app_id, "cover_letter", letter["latest_version"]["id"]).status_code == 200
    body = client.get(f"/api/applications/{app_id}/documents").json()
    assert body["editable"] is True and body["own_documents"] == []
    assert {s["kind"]: (s["document"]["id"], s["version"]["version_no"]) for s in body["selections"]} == \
           {"resume": (resume["id"], 1), "cover_letter": (letter["id"], 1)}
    assert "content" not in str(body)  # metadata only
    # Newer versions and master changes never move a selection.
    v2 = add(client, resume["id"], V2).json()["latest_version"]
    other = up(client, V2, title="Another resume").json()
    client.patch(f"{URL}/{other['id']}", json={"is_master": True})
    client.patch(f"{URL}/{resume['id']}", json={"is_master": True})
    sel = client.get(f"/api/applications/{app_id}/documents").json()["selections"]
    resume_sel = next(s for s in sel if s["kind"] == "resume")
    assert resume_sel["version"]["id"] == resume["latest_version"]["id"] and resume_sel["document"]["latest_version"]["id"] == v2["id"]
    # Replacing changes only that kind; clearing never deletes the document.
    assert pick(client, app_id, "resume", v2["id"]).status_code == 200
    assert selected(client, app_id) == {"resume": v2["id"], "cover_letter": letter["latest_version"]["id"]}
    assert client.delete(f"/api/applications/{app_id}/documents/selection/cover_letter").status_code == 204
    assert client.delete(f"/api/applications/{app_id}/documents/selection/cover_letter").status_code == 204  # idempotent
    assert selected(client, app_id) == {"resume": v2["id"]}
    assert client.get(f"{URL}/versions/{letter['latest_version']['id']}/content").content == DOCX_BYTES
    assert (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json()) == before


def test_ownership_kind_and_missing_records(client: TestClient, db_session: Session) -> None:
    mine, theirs = draft(db_session), draft(db_session, "Other Co")
    own = doc(db_session, "resume", mine.id, title="Tailored")
    own_v = version(db_session, own, file(db_session))
    foreign = doc(db_session, "resume", theirs.id, title="Theirs")
    foreign_v = version(db_session, foreign, file(db_session, b"%PDF-1.4 theirs"))
    db_session.commit()  # the API shares this session; a refusal's rollback must not undo the setup
    a = str(mine.id)
    r = pick(client, a, "resume", str(own_v.id))  # its own document
    assert r.status_code == 200 and [d["id"] for d in r.json()["own_documents"]] == [str(own.id)]
    checks = [
        (pick(client, a, "resume", str(foreign_v.id)), 409, "another application"),
        (pick(client, a, "cover_letter", str(own_v.id)), 422, "belongs to a resume, not a cover letter"),
        (pick(client, a, "resume", str(uuid.uuid4())), 404, "Document version not found"),
        (pick(client, str(uuid.uuid4()), "resume", str(own_v.id)), 404, "Application not found"),
        (pick(client, a, "photo", str(own_v.id)), 422, ""),
        (client.put(f"/api/applications/{a}/documents/selection/resume", json={"version_id": "nope"}), 422, ""),
        (client.get(f"/api/applications/{uuid.uuid4()}/documents"), 404, "Application not found"),
        (pick(client, a, "resume", str(foreign_v.id), **{"X-CareerOps-Request": "0"}), 403, ""),  # CSRF
    ]
    for r, code, text in checks:
        assert r.status_code == code and text in r.text, r.text
    assert selected(client, a) == {"resume": str(own_v.id)}  # refusals changed nothing
    db_session.expire_all()
    assert db_session.scalars(select(ApplicationDocumentSelection.application_id)).all() == [mine.id]


def test_submission_keeps_the_selection_and_freezes_it(client: TestClient) -> None:
    app_id = new_draft(client)
    v1 = up(client, PDF_BYTES).json()["latest_version"]["id"]
    pick(client, app_id, "resume", v1)
    job_id = client.get(f"/api/applications/{app_id}").json()["job_id"]
    assert client.post("/api/applications", json={"job_id": job_id, "applied_date": "2026-11-20",
                                                   "submission_confirmed": True}).status_code == 201
    body = client.get(f"/api/applications/{app_id}/documents").json()
    assert body["editable"] is False and selected(client, app_id) == {"resume": v1}
    other = up(client, V2, title="Other").json()["latest_version"]["id"]
    for r in (pick(client, app_id, "resume", other), client.delete(f"/api/applications/{app_id}/documents/selection/resume")):
        assert r.status_code == 409 and "recorded as submitted" in r.json()["detail"]
    assert selected(client, app_id) == {"resume": v1}
    assert client.delete(f"{URL}/versions/{v1}").status_code == 409  # a selected version stays


def test_a_failed_selection_rolls_back(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    app_id = new_draft(client)
    v1 = up(client, PDF_BYTES).json()["latest_version"]["id"]
    v2 = up(client, V2, title="Other").json()["latest_version"]["id"]
    pick(client, app_id, "resume", v1)

    def fail() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db_session, "commit", fail)
    with pytest.raises(RuntimeError):
        service.select_version(db_session, uuid.UUID(app_id), "resume", uuid.UUID(v2))
    monkeypatch.undo()
    assert selected(client, app_id) == {"resume": v1}


# --- concurrency (separate connections; these commit, so they clean up) -------------------------------------------

def _fixture(engine: Engine) -> dict[str, Any]:
    data = PDF_BYTES + f"% selection race {uuid.uuid4()}\n".encode()
    with Session(engine) as s:
        app = draft(s, "Race Co")
        d = doc(s, "resume", title="Concurrency test")
        v1 = version(s, d, file(s, data))
        v2 = version(s, d, s.get(DocumentFile, hashlib.sha256(data).hexdigest()), 2)
        s.commit()
        return {"app": app.id, "job": app.job_id, "doc": d.id, "v1": v1.id, "v2": v2.id, "sha": hashlib.sha256(data).hexdigest()}


def _cleanup(engine: Engine, f: dict[str, Any]) -> None:
    with Session(engine) as s:
        s.execute(delete(ApplicationDocumentSelection).where(ApplicationDocumentSelection.application_id == f["app"]))
        s.execute(delete(Document).where(Document.application_id == f["app"]))  # copies (owned documents) block it
        s.execute(delete(Application).where(Application.id == f["app"]))  # selections cascade
        s.execute(delete(Job).where(Job.id == f["job"]))
        s.execute(delete(Document).where(Document.id == f["doc"]))
        s.execute(delete(DocumentFile).where(DocumentFile.sha256 == f["sha"]))
        s.commit()


def _race(engine: Engine, hold: Any, operation: Any) -> object:
    """Transaction A runs `hold` (uncommitted) while B runs `operation(session)`; B must wait for A, then see its outcome."""
    result: list[object] = []

    def select_b() -> None:
        with Session(engine) as s:
            try:
                result.append(operation(s))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    with Session(engine) as a:
        hold(a)
        b = threading.Thread(target=select_b)
        b.start()
        b.join(timeout=1.0)
        assert b.is_alive() and result == []
        a.commit()
    b.join(timeout=10)
    return result[0]


def test_a_submission_racing_a_selection_wins(engine: Engine) -> None:
    """Without the application lock the selection would read "preparing" and attach itself to a submitted application."""
    f = _fixture(engine)
    try:
        outcome = _race(engine, lambda a: a.execute(Application.__table__.update().where(Application.id == f["app"])
                                                    .values(status="applied", applied_date=date(2026, 11, 20))),
                        lambda s: service.select_version(s, f["app"], "resume", f["v1"]))
        assert "recorded as submitted" in str(outcome), outcome
        with Session(engine) as s:
            assert s.scalars(select(ApplicationDocumentSelection).where(ApplicationDocumentSelection.application_id == f["app"])).all() == []
    finally:
        _cleanup(engine, f)


def test_a_version_deleted_during_selection_is_reported_missing(engine: Engine) -> None:
    """Deletion of v1 is in progress (document locked, row deleted, not committed). The selection waits for it, then
    reports the version missing instead of failing on the foreign key."""
    f = _fixture(engine)

    def delete_v1(a: Session) -> None:
        a.scalar(select(Document).where(Document.id == f["doc"]).with_for_update())
        a.execute(delete(DocumentVersion).where(DocumentVersion.id == f["v1"]))

    try:
        outcome = _race(engine, delete_v1, lambda s: service.select_version(s, f["app"], "resume", f["v1"]))
        assert isinstance(outcome, DocumentNotFoundError), outcome
    finally:
        _cleanup(engine, f)
