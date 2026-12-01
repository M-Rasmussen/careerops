"""Stage 2C.6A: deleting an application that owns documents (explicit delete-or-keep choice). Synthetic data only."""

import hashlib
import threading
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationDocumentSelection, Document, DocumentFile, DocumentVersion, Job
from app.services import applications as applications_service
from app.services import document_storage as storage
from app.services import documents as service
from tests.test_document_library import doc, draft, file, select_version, version
from tests.test_document_versions import PDF, V2

SHARED, OWN = b"%PDF-1.4 shared synthetic resume", b"%PDF-1.4 the draft's own tailored resume"


def setup(db: Session) -> dict[str, Any]:
    """Draft A owns a document (v1 shares bytes with the library master, v2 is its own) and selects its v2.
    Draft B owns another document and selects the library master."""
    a, b = draft(db), draft(db, "Other Co")
    shared, own = file(db, SHARED), file(db, OWN)
    master = doc(db, "resume", title="Master resume", is_master=True)
    master_v = version(db, master, shared)
    owned = doc(db, "resume", a.id, title="Tailored resume")
    version(db, owned, shared)
    owned_v2 = version(db, owned, own, 2)
    other = doc(db, "cover_letter", b.id, title="B's letter")
    version(db, other, file(db, b"%PDF-1.4 B's letter"))
    select_version(db, a, owned_v2)
    select_version(db, b, master_v)
    db.commit()  # the API shares this session; a refusal's rollback must not undo the setup
    return {"a": a.id, "b": b.id, "master": master.id, "owned": owned.id, "other": other.id}


def snapshot(db: Session) -> tuple[Any, ...]:
    db.expire_all()
    rows = lambda model: sorted(map(str, db.execute(select(model.__table__)).all()))  # noqa: E731
    return tuple(rows(m) for m in (Application, Document, DocumentVersion, DocumentFile, ApplicationDocumentSelection))


def test_a_draft_without_documents_is_deleted_as_before(client: TestClient) -> None:
    job = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}).json()
    app_id = client.post(f"/api/jobs/{job['id']}/application-draft").json()["application"]["id"]
    assert client.delete(f"/api/applications/{app_id}").status_code == 204
    assert client.get(f"/api/applications/{app_id}").status_code == 404
    assert client.get(f"/api/jobs/{job['id']}").status_code == 200  # the saved job stays
    assert client.delete(f"/api/applications/{uuid.uuid4()}?documents=keep").status_code == 404


def test_owning_documents_requires_an_explicit_choice(client: TestClient, db_session: Session) -> None:
    ids = setup(db_session)
    before = snapshot(db_session)
    r = client.delete(f"/api/applications/{ids['a']}")
    assert r.status_code == 409 and "documents=delete" in r.json()["detail"] and "documents=keep" in r.json()["detail"]
    assert client.delete(f"/api/applications/{ids['a']}?documents=maybe").status_code == 422
    assert client.delete(f"/api/applications/{ids['a']}?documents=delete", headers={"X-CareerOps-Request": "0"}).status_code == 403
    assert snapshot(db_session) == before


def test_delete_choice_removes_only_the_applications_own_documents(client: TestClient, db_session: Session) -> None:
    ids = setup(db_session)
    profile = client.patch("/api/applicant-profile", json={"first_name": "Jordan"}).json()
    assert client.delete(f"/api/applications/{ids['a']}?documents=delete").status_code == 204
    db_session.expire_all()
    assert db_session.get(Application, ids["a"]) is None and db_session.get(Document, ids["owned"]) is None
    assert not db_session.scalar(select(func.count()).select_from(DocumentVersion).where(DocumentVersion.document_id == ids["owned"]))
    assert db_session.get(DocumentFile, hashlib.sha256(OWN).hexdigest()) is None  # unshared bytes removed
    assert storage.read(db_session, hashlib.sha256(SHARED).hexdigest()) == SHARED  # still the master's
    assert db_session.get(Document, ids["master"]).is_master is True
    # Draft B, its document and its selection of the master are untouched.
    assert db_session.get(Application, ids["b"]) is not None and db_session.get(Document, ids["other"]) is not None
    assert [s.application_id for s in db_session.scalars(select(ApplicationDocumentSelection))] == [ids["b"]]
    assert client.get("/api/applicant-profile").json() == profile


def test_keep_choice_moves_the_documents_into_the_library(client: TestClient, db_session: Session) -> None:
    ids = setup(db_session)
    files = db_session.scalar(select(func.count()).select_from(DocumentFile))
    versions = client.get(f"/api/documents/{ids['owned']}").json()["versions"]
    assert client.delete(f"/api/applications/{ids['a']}?documents=keep").status_code == 204
    kept = client.get(f"/api/documents/{ids['owned']}").json()
    assert (kept["application_id"], kept["is_master"], kept["versions"]) == (None, False, versions)
    assert ids["owned"] in {uuid.UUID(d["id"]) for d in client.get("/api/documents").json()}
    assert db_session.scalar(select(func.count()).select_from(DocumentFile)) == files
    assert client.get(f"/api/documents/{ids['master']}").json()["is_master"] is True  # the master is still the master
    assert client.patch(f"/api/documents/{ids['owned']}", json={"title": "Now a library resume"}).status_code == 200


def test_submitted_applications_are_never_deleted(client: TestClient, db_session: Session) -> None:
    """With or without documents, and whatever the document choice: refused, and nothing changes."""
    ids = setup(db_session)
    submitted = db_session.get(Application, ids["b"])  # owns a document and selects the library master
    submitted.status, submitted.applied_date = "applied", date(2026, 11, 20)
    job = client.post("/api/jobs", json={"company": "Plain Co", "title": "Engineer"}).json()
    plain = client.post("/api/applications", json={"job_id": job["id"], "applied_date": "2026-11-20",
                                                     "submission_confirmed": True}).json()  # no documents
    db_session.commit()
    before = snapshot(db_session)
    for app_id, choice in ((ids["b"], ""), (ids["b"], "?documents=delete"), (ids["b"], "?documents=keep"), (plain["id"], "")):
        r = client.delete(f"/api/applications/{app_id}{choice}")
        assert r.status_code == 409 and "can't be deleted" in r.json()["detail"], (app_id, choice)
    with pytest.raises(applications_service.SubmittedApplicationProtected):  # enforced by the service itself
        applications_service.delete_application(db_session, db_session.get(Application, ids["b"]), "delete")
    with pytest.raises(applications_service.DraftDeletionRefused, match="Not drafts"):  # and the drafts script
        applications_service.delete_drafts(db_session, [ids["a"], ids["b"]], apply=True, documents="delete")
    assert snapshot(db_session) == before
    assert client.patch(f"/api/documents/{ids['other']}", json={"title": "Changed"}).status_code == 409  # still frozen


def test_a_submission_racing_a_deletion_wins(engine: Engine) -> None:
    """The draft is being submitted (row updated, not yet committed) when its deletion starts. The deletion waits for the
    row, then sees the submission and refuses. Reading the status without the lock would see a draft and delete the
    submitted application. Separate connections; commits, so it cleans up."""
    with Session(engine) as s:
        app = draft(s, "Race Co")
        owned = doc(s, "resume", app.id, title="Concurrency test")
        version(s, owned, file(s, SHARED + b" race"))
        s.commit()
        app_id, doc_id, job_id = app.id, owned.id, app.job_id
    result: list[object] = []

    def remove() -> None:
        with Session(engine) as s:
            try:
                result.append(applications_service.delete_application(s, s.get(Application, app_id), "delete"))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    try:
        with Session(engine) as a:
            a.execute(Application.__table__.update().where(Application.id == app_id)
                      .values(status="applied", applied_date=date(2026, 11, 20)))  # the submission, in progress
            b = threading.Thread(target=remove)
            b.start()
            b.join(timeout=1.0)
            assert b.is_alive() and result == []
            a.commit()
        b.join(timeout=10)
        assert len(result) == 1 and isinstance(result[0], applications_service.SubmittedApplicationProtected), result
        with Session(engine) as s:
            assert s.get(Application, app_id).status == "applied" and s.get(Document, doc_id) is not None
    finally:
        with Session(engine) as s:
            s.execute(delete(Document).where(Document.id == doc_id))
            s.execute(delete(Application).where(Application.id == app_id))
            s.execute(delete(Job).where(Job.id == job_id))
            s.execute(delete(DocumentFile).where(DocumentFile.sha256 == hashlib.sha256(SHARED + b" race").hexdigest()))
            s.commit()


def test_the_drafts_script_needs_the_same_choice(db_session: Session) -> None:
    ids = setup(db_session)
    before = snapshot(db_session)
    with pytest.raises(applications_service.DraftDeletionRefused, match="--documents"):
        applications_service.delete_drafts(db_session, [ids["a"], ids["b"]], apply=True)
    assert snapshot(db_session) == before
    report = applications_service.delete_drafts(db_session, [ids["a"], ids["b"]], apply=False, documents="delete")  # dry run
    assert sorted(r["documents"] for r in report) == ["1", "1"] and snapshot(db_session) == before
    applications_service.delete_drafts(db_session, [ids["a"], ids["b"]], apply=True, documents="keep")
    db_session.expire_all()
    assert db_session.get(Document, ids["owned"]).application_id is None and db_session.get(Document, ids["other"]).application_id is None


def test_a_failure_rolls_the_whole_deletion_back(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = setup(db_session)
    before = snapshot(db_session)

    def fail(*_: object) -> bool:
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(storage, "delete_if_unreferenced", fail)
    with pytest.raises(RuntimeError):
        applications_service.delete_application(db_session, db_session.get(Application, ids["a"]), "delete")
    assert snapshot(db_session) == before


def test_deleting_an_application_while_its_document_gets_a_version_does_not_deadlock(engine: Engine) -> None:
    """Upload B is queued for the document (lock held by A); deletion C then starts. B took the application lock before
    queueing for the document, so C waits for B instead of taking the application and blocking B: no deadlock. Then B
    adds its version and C deletes the application with everything. Separate connections; commits, so it cleans up."""
    with Session(engine) as s:
        app = draft(s, "Concurrency Co")
        owned = doc(s, "resume", app.id, title="Concurrency test")
        version(s, owned, file(s, SHARED + b" concurrency"))
        s.commit()
        app_id, doc_id, job_id = app.id, owned.id, app.job_id
    hashes = [hashlib.sha256(x).hexdigest() for x in (SHARED + b" concurrency", V2)]
    results: dict[str, object] = {}

    def run(name: str, fn: Any) -> None:
        with Session(engine) as s:
            try:
                results[name] = fn(s)
            except Exception as exc:  # noqa: BLE001
                results[name] = exc

    upload = lambda s: service.add_version(s, doc_id, filename=None, data=V2, validated=PDF, library_limit=10**12)  # noqa: E731
    remove = lambda s: applications_service.delete_application(s, s.get(Application, app_id), "delete")  # noqa: E731
    try:
        with Session(engine) as a:
            a.scalar(select(Document).where(Document.id == doc_id).with_for_update())  # another change to the document
            b = threading.Thread(target=run, args=("upload", upload))
            b.start()
            b.join(timeout=0.7)
            c = threading.Thread(target=run, args=("delete", remove))
            c.start()
            c.join(timeout=0.7)
            assert b.is_alive() and c.is_alive() and results == {}
            a.commit()
        b.join(timeout=10)
        c.join(timeout=10)
        assert getattr(results["upload"], "latest_version").version_no == 2 and results["delete"] is None, results
        with Session(engine) as s:
            assert s.get(Application, app_id) is None and s.get(Document, doc_id) is None
            assert not s.scalar(select(func.count()).select_from(DocumentFile).where(DocumentFile.sha256.in_(hashes)))
    finally:
        with Session(engine) as s:
            s.execute(delete(Document).where(Document.id == doc_id))
            s.execute(delete(Application).where(Application.id == app_id))
            s.execute(delete(Job).where(Job.id == job_id))
            s.execute(delete(DocumentFile).where(DocumentFile.sha256.in_(hashes)))
            s.commit()
