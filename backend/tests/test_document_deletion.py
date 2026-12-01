"""Stage 2C.5C: deleting library documents and versions, and the submitted-application rule for every document change.
Synthetic documents, test database only."""

import hashlib
import threading
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.models import Application, Document, DocumentFile, DocumentVersion
from app.services import document_storage as storage
from app.services import documents as service
from tests.resume_fixtures import FICTIONAL_RESUME, make_pdf
from tests.test_document_library import doc, draft, file, select_version, version
from tests.test_document_versions import PDF, V2, _cleanup, _committed_docs, add, patch
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, URL, counts, up

V3 = make_pdf([[*FICTIONAL_RESUME, "Revision 3"]])


def stored(db: Session, data: bytes) -> bool:
    return db.get(DocumentFile, hashlib.sha256(data).hexdigest()) is not None


def versions(client: TestClient, doc_id: str) -> list[dict[str, Any]]:
    return client.get(f"{URL}/{doc_id}").json()["versions"]


def test_deleting_a_document_removes_its_versions_and_unshared_bytes_only(client: TestClient, db_session: Session) -> None:
    client.patch("/api/applicant-profile", json={"first_name": "Jordan"})
    app_id = client.post(f"/api/jobs/{client.post('/api/jobs', json={'company': 'Example Co', 'title': 'Engineer'}).json()['id']}/application-draft").json()["application"]["id"]
    before = (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/preparation").json())
    a = up(client, PDF_BYTES, title="Resume A").json()
    assert add(client, a["id"], DOCX_BYTES).status_code == 201
    b = up(client, PDF_BYTES, kind="cover_letter", title="Shares A's first file").json()
    storage.store(db_session, b"%PDF-1.4 unrelated orphan", "application/pdf")  # an unused file from elsewhere
    used = storage.usage(db_session)

    assert client.delete(f"{URL}/{a['id']}").status_code == 204
    assert client.get(f"{URL}/{a['id']}").status_code == 404
    assert client.get(f"{URL}/versions/{a['latest_version']['id']}/content").status_code == 404
    assert stored(db_session, PDF_BYTES) and not stored(db_session, DOCX_BYTES)  # shared bytes kept, unshared removed
    assert stored(db_session, b"%PDF-1.4 unrelated orphan")  # not swept up as a side effect
    assert storage.usage(db_session) == used - len(DOCX_BYTES)  # quota reclaimed
    assert client.get(f"{URL}/versions/{b['latest_version']['id']}/content").content == PDF_BYTES
    assert client.delete(f"{URL}/{a['id']}").status_code == 404
    assert (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/preparation").json()) == before


def test_deleting_versions_keeps_the_rest_and_never_reuses_numbers(client: TestClient, db_session: Session) -> None:
    d = up(client, PDF_BYTES).json()["id"]
    add(client, d, DOCX_BYTES)
    add(client, d, V2)
    v3, v2, v1 = versions(client, d)
    assert client.delete(f"{URL}/versions/{v2['id']}").status_code == 204
    assert [v["id"] for v in versions(client, d)] == [v3["id"], v1["id"]] and not stored(db_session, DOCX_BYTES)
    assert client.get(f"{URL}/versions/{v1['id']}/content").content == PDF_BYTES
    current = client.delete(f"{URL}/versions/{v3['id']}")  # the current version
    assert current.status_code == 409 and "current version" in current.json()["detail"]
    assert client.delete(f"{URL}/versions/{v1['id']}").status_code == 204
    assert client.delete(f"{URL}/versions/{v3['id']}").status_code == 409  # also the last one: the document keeps it
    assert add(client, d, V3).json()["latest_version"]["version_no"] == 4  # numbers only go up
    assert client.delete(f"{URL}/versions/{uuid.uuid4()}").status_code == 404
    assert client.get(f"{URL}/versions/{v3['id']}/content").content == V2


def test_selected_master_and_application_documents_are_protected(client: TestClient, db_session: Session) -> None:
    selected = up(client, PDF_BYTES, title="Selected").json()
    add(client, selected["id"], V2)
    v2, v1 = versions(client, selected["id"])
    select_version(db_session, draft(db_session), db_session.get(DocumentVersion, uuid.UUID(v1["id"])))
    owned = doc(db_session, "resume", draft(db_session).id, title="Application's own")
    version(db_session, owned, file(db_session), 1)
    version(db_session, owned, file(db_session, b"%PDF-1.4 owned v2"), 2)
    db_session.commit()  # the API shares this session; its rollback on a refusal must not undo the setup
    master = up(client, DOCX_BYTES, kind="cover_letter", title="Master").json()
    patch(client, master["id"], {"is_master": True})
    before = counts(db_session)

    refusals = {
        f"{URL}/versions/{v1['id']}": "An application has selected this version",
        f"{URL}/{selected['id']}": "An application has selected this document",
        f"{URL}/{master['id']}": "Clear it as master first",
        f"{URL}/{owned.id}": "belongs to an application",
        f"{URL}/versions/{db_session.scalar(select(DocumentVersion.id).where(DocumentVersion.document_id == owned.id, DocumentVersion.version_no == 1))}": "belongs to an application",
    }
    for url, reason in refusals.items():
        r = client.delete(url)
        assert r.status_code == 409 and reason in r.json()["detail"], (url, r.text)
    assert counts(db_session) == before
    assert client.delete(f"{URL}/{selected['id']}", headers={"X-CareerOps-Request": "0"}).status_code == 403  # CSRF
    assert client.delete(f"{URL}/{selected['id']}", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert counts(db_session) == before
    assert patch(client, master["id"], {"is_master": False}).status_code == 200
    assert client.delete(f"{URL}/{master['id']}").status_code == 204  # once explicitly cleared
    assert client.delete(f"{URL}/versions/{v2['id']}").status_code == 409  # still the current version


def test_a_submitted_applications_documents_never_change(client: TestClient, db_session: Session) -> None:
    preparing, submitted = draft(db_session), draft(db_session, "Other Co")
    submitted.status, submitted.applied_date = "applied", date(2026, 11, 20)
    docs, pdf = {}, file(db_session, PDF_BYTES)
    for app in (preparing, submitted):
        docs[app.id] = d = doc(db_session, "resume", app.id, title="Tailored resume")
        version(db_session, d, pdf)
    db_session.commit()
    frozen, open_ = str(docs[submitted.id].id), str(docs[preparing.id].id)
    before = counts(db_session)
    for r in (patch(client, frozen, {"title": "Changed"}), add(client, frozen, V2), client.delete(f"{URL}/{frozen}")):
        assert r.status_code == 409, r.text
    assert counts(db_session) == before and client.get(f"{URL}/{frozen}").json()["title"] == "Tailored resume"
    assert patch(client, open_, {"title": "Still preparing"}).status_code == 200  # a draft's documents can change
    assert add(client, open_, V2).status_code == 201
    db_session.expire_all()
    assert db_session.get(Application, submitted.id).status == "applied"


def test_a_failed_deletion_rolls_everything_back(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    d = uuid.UUID(up(client, PDF_BYTES).json()["id"])
    before = counts(db_session)

    def fail(*_: object) -> bool:
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(storage, "delete_if_unreferenced", fail)
    with pytest.raises(RuntimeError):
        service.delete_document(db_session, d)
    assert counts(db_session) == before and db_session.get(Document, d) is not None


def test_deleting_a_version_waits_for_an_upload_to_the_same_document(engine: Engine) -> None:
    """While upload A (holding the document lock) adds version 2, deleting version 1 waits; then version 1 is no longer
    the current one and is deleted. Without the lock the deletion would see version 1 as current and refuse."""
    [d], blobs = _committed_docs(engine, 1)
    result: list[object] = []
    with Session(engine) as s:
        v1 = s.scalar(select(DocumentVersion.id).where(DocumentVersion.document_id == d))

    def delete_v1() -> None:
        with Session(engine) as s:
            try:
                result.append(service.delete_version(s, v1))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    try:
        with Session(engine) as a:
            locked = a.scalar(select(Document).where(Document.id == d).with_for_update())
            version(a, locked, a.get(DocumentFile, hashlib.sha256(blobs[0]).hexdigest()), 2)
            b = threading.Thread(target=delete_v1)
            b.start()
            b.join(timeout=1.0)
            assert b.is_alive() and result == []
            a.commit()
        b.join(timeout=10)
        assert result == [None]
        with Session(engine) as s:
            assert list(s.scalars(select(DocumentVersion.version_no).where(DocumentVersion.document_id == d))) == [2]
    finally:
        _cleanup(engine, blobs)


def test_deleting_a_document_keeps_bytes_an_upload_is_reusing(engine: Engine) -> None:
    """Document X is deleted while another upload stores the same bytes for a new document. Whichever order the two
    commit in, the bytes stay for the new document, and both operations succeed."""
    [x], blobs = _committed_docs(engine, 1)
    result: list[object] = []

    def delete_x() -> None:
        with Session(engine) as s:
            try:
                result.append(service.delete_document(s, x))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    try:
        with Session(engine) as a:  # the upload, in progress: it holds a key-share lock on the stored file
            y = Document(id=uuid.uuid4(), kind="resume", title="Concurrency test")
            stored_file = storage.store_within_quota(a, blobs[0], "application/pdf", 10**12)
            a.add(y)
            a.flush()
            a.add(DocumentVersion(id=uuid.uuid4(), document_id=y.id, version_no=1, file_sha256=stored_file.sha256, source="upload"))
            a.flush()
            b = threading.Thread(target=delete_x)
            b.start()
            b.join(timeout=1.0)
            assert b.is_alive() and result == []  # waiting to remove the bytes the upload is using
            a.commit()
        b.join(timeout=10)
        assert result == [None]
        with Session(engine) as s:
            assert s.get(Document, x) is None and storage.read(s, stored_file.sha256) == blobs[0]
    finally:
        _cleanup(engine, blobs)
