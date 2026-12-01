"""Stage 2C.6B.2: copying a library document version into a Preparing application. Synthetic data, test database only."""

import hashlib
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Application, ApplicationDocumentSelection, Document, DocumentFile, DocumentVersion
from app.services import application_documents as service
from app.services import document_storage as storage
from app.services.documents import DocumentNotFoundError
from tests.test_application_document_selection import _cleanup, _fixture, _race, new_draft, pick, selected
from tests.test_document_deletion import V3
from tests.test_document_library import doc, draft, file, version
from tests.test_document_versions import V2, add
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, URL, counts, up


def copy(client: TestClient, app_id: str, version_id: str, **headers: str) -> Any:
    return client.post(f"/api/applications/{app_id}/documents", json={"source_version_id": version_id}, headers=headers)


def test_copying_library_versions_into_a_draft(client: TestClient, db_session: Session) -> None:
    app_id = new_draft(client)
    before = (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json())
    master = up(client, PDF_BYTES, title="Master resume", filename="Resume.pdf").json()
    client.patch(f"{URL}/{master['id']}", json={"is_master": True})
    letter = up(client, DOCX_BYTES, kind="cover_letter", title="Letter").json()
    source_v1 = master["latest_version"]
    files, used = counts(db_session)[2], storage.usage(db_session)

    r = copy(client, app_id, source_v1["id"])
    assert r.status_code == 201, r.text
    c = r.json()
    assert (c["application_id"], c["kind"], c["title"], c["is_master"]) == (app_id, "resume", "Master resume", False)
    [v] = c["versions"]
    assert (v["version_no"], v["source"], v["copied_from_version_id"]) == (1, "copied", source_v1["id"])
    assert {k: v[k] for k in ("sha256", "media_type", "size_bytes", "page_count", "original_filename")} == \
           {k: source_v1[k] for k in ("sha256", "media_type", "size_bytes", "page_count", "original_filename")}
    assert (counts(db_session)[2], storage.usage(db_session)) == (files, used)  # same bytes: no new storage or quota
    assert copy(client, app_id, letter["latest_version"]["id"]).json()["kind"] == "cover_letter"
    second = copy(client, app_id, source_v1["id"]).json()  # an alternative tailored copy is allowed
    assert second["id"] != c["id"]

    # Available to the application, owned by it, not in the library and not selected automatically.
    docs = client.get(f"/api/applications/{app_id}/documents").json()
    assert len(docs["own_documents"]) == 3 and docs["selections"] == []
    assert c["id"] not in {d["id"] for d in client.get(URL).json()}
    assert pick(client, app_id, "resume", v["id"]).status_code == 200 and selected(client, app_id) == {"resume": v["id"]}

    # Copy and source evolve independently.
    assert add(client, c["id"], V2).json()["latest_version"]["version_no"] == 2
    assert add(client, master["id"], V3).json()["latest_version"]["version_no"] == 2
    assert [x["sha256"] for x in client.get(f"{URL}/{master['id']}").json()["versions"]][1] == source_v1["sha256"]
    copy_now = client.get(f"{URL}/{c['id']}").json()
    assert [x["version_no"] for x in copy_now["versions"]] == [2, 1] and copy_now["versions"][1] == v
    assert client.get(f"{URL}/{master['id']}").json()["is_master"] is True
    assert selected(client, app_id) == {"resume": v["id"]}  # the new copy version doesn't move the selection
    assert (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json()) == before

    # Deleting the source later keeps the copy's bytes; only the provenance link is cleared (ON DELETE SET NULL).
    client.patch(f"{URL}/{master['id']}", json={"is_master": False})
    assert client.delete(f"{URL}/{master['id']}").status_code == 204
    assert client.get(f"{URL}/versions/{v['id']}/content").content == PDF_BYTES
    assert client.get(f"{URL}/{c['id']}").json()["versions"][1]["copied_from_version_id"] is None


def test_refused_copies_change_nothing(client: TestClient, db_session: Session) -> None:
    mine, theirs = draft(db_session), draft(db_session, "Other Co")
    submitted = draft(db_session, "Submitted Co")
    submitted.status, submitted.applied_date = "applied", date(2026, 11, 20)
    shared = file(db_session)
    library_v = version(db_session, doc(db_session, title="Library"), shared)
    theirs_v = version(db_session, doc(db_session, "resume", theirs.id, title="Theirs"), shared)
    own_v = version(db_session, doc(db_session, "resume", mine.id, title="Own copy"), shared)
    db_session.commit()  # the API shares this session; a refusal's rollback must not undo the setup
    before = counts(db_session)
    checks = [
        (copy(client, str(mine.id), str(theirs_v.id)), 409, "Only library documents"),  # another application's
        (copy(client, str(mine.id), str(own_v.id)), 409, "Only library documents"),  # no copies of copies
        (copy(client, str(submitted.id), str(library_v.id)), 409, "recorded as submitted"),
        (copy(client, str(mine.id), str(uuid.uuid4())), 404, "Document version not found"),
        (copy(client, str(uuid.uuid4()), str(library_v.id)), 404, "Application not found"),
        (client.post(f"/api/applications/{mine.id}/documents", json={"source_version_id": str(library_v.id), "title": "x"}), 422, ""),
        (copy(client, str(mine.id), str(library_v.id), **{"X-CareerOps-Request": "0"}), 403, ""),
    ]
    for r, code, text in checks:
        assert r.status_code == code and text in r.text, r.text
    assert counts(db_session) == before


def test_a_failed_copy_rolls_back(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    app_id = uuid.UUID(new_draft(client))
    v1 = uuid.UUID(up(client, PDF_BYTES).json()["latest_version"]["id"])
    before = counts(db_session)

    def fail() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db_session, "commit", fail)
    with pytest.raises(RuntimeError):
        service.copy_version(db_session, app_id, v1)
    monkeypatch.undo()
    assert counts(db_session) == before


def _owned(engine: Engine, app_id: uuid.UUID) -> list[Document]:
    with Session(engine) as s:
        return list(s.scalars(select(Document).where(Document.application_id == app_id)))


def test_a_submission_racing_a_copy_wins(engine: Engine) -> None:
    """Without the application lock the copy would read "preparing" and add a document to a submitted application."""
    f = _fixture(engine)
    try:
        outcome = _race(engine, lambda a: a.execute(Application.__table__.update().where(Application.id == f["app"])
                                                    .values(status="applied", applied_date=date(2026, 11, 20))),
                        lambda s: service.copy_version(s, f["app"], f["v1"]))
        assert "recorded as submitted" in str(outcome), outcome
        assert _owned(engine, f["app"]) == []
    finally:
        _cleanup(engine, f)


def test_a_source_deleted_during_copying_is_reported_missing(engine: Engine) -> None:
    """Deleting source v1 is in progress; the copy waits for it, then reports the version missing (not a database error)."""
    f = _fixture(engine)

    def delete_v1(a: Session) -> None:
        a.scalar(select(Document).where(Document.id == f["doc"]).with_for_update())
        a.execute(delete(DocumentVersion).where(DocumentVersion.id == f["v1"]))

    try:
        outcome = _race(engine, delete_v1, lambda s: service.copy_version(s, f["app"], f["v1"]))
        assert isinstance(outcome, DocumentNotFoundError), outcome
        assert _owned(engine, f["app"]) == []
    finally:
        _cleanup(engine, f)


# --- Stage 2C.9B.2: deleting an application's own copy ------------------------------------------------------------

def _draft_with_copy(client: TestClient) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """A draft, a library resume, and the draft's copy of it with a second (unshared) version."""
    app_id = new_draft(client)
    source = up(client, PDF_BYTES, title="Library resume").json()
    c = copy(client, app_id, source["latest_version"]["id"]).json()
    assert add(client, c["id"], V2).status_code == 201
    return app_id, source, c


def test_deleting_an_unselected_copy_removes_only_its_own_bytes(client: TestClient, db_session: Session) -> None:
    app_id, source, c = _draft_with_copy(client)
    before = (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json(),
              client.get(f"/api/applications/{app_id}").json())
    used = storage.usage(db_session)
    r = client.delete(f"/api/applications/{app_id}/documents/{c['id']}")
    assert r.status_code == 204, r.text
    assert client.get(f"{URL}/{c['id']}").status_code == 404
    assert client.get(f"/api/applications/{app_id}/documents").json()["own_documents"] == []
    assert counts(db_session) == (1, 1, 1)  # only the library resume and its (formerly shared) file remain
    assert client.get(f"{URL}/versions/{source['latest_version']['id']}/content").content == PDF_BYTES
    assert storage.usage(db_session) == used - len(V2)  # the copy's own version 2 bytes were reclaimed
    assert (client.get("/api/applicant-profile").json(), client.get(f"/api/applications/{app_id}/applicant-info").json(),
            client.get(f"/api/applications/{app_id}").json()) == before
    assert client.delete(f"/api/applications/{app_id}/documents/{c['id']}").status_code == 404


def test_refused_copy_deletions_change_nothing(client: TestClient, db_session: Session) -> None:
    app_id, source, c = _draft_with_copy(client)
    other_app = new_draft(client, "Other Co")
    theirs = copy(client, other_app, source["latest_version"]["id"]).json()
    assert pick(client, app_id, "resume", c["latest_version"]["id"]).status_code == 200  # the copy's version 1 is selected
    before = counts(db_session)
    checks = [
        (client.delete(f"/api/applications/{app_id}/documents/{c['id']}"), 409, "Clear or change the selection first"),
        (client.delete(f"/api/applications/{app_id}/documents/{theirs['id']}"), 404, "Document not found"),
        (client.delete(f"/api/applications/{app_id}/documents/{source['id']}"), 409, "library document"),
        (client.delete(f"/api/applications/{app_id}/documents/{uuid.uuid4()}"), 404, "Document not found"),
        (client.delete(f"/api/applications/{uuid.uuid4()}/documents/{c['id']}"), 404, "Application not found"),
        (client.delete(f"/api/applications/{app_id}/documents/{c['id']}", headers={"X-CareerOps-Request": "0"}), 403, ""),
    ]
    for r, code, text in checks:
        assert r.status_code == code and text in r.text, r.text
    assert counts(db_session) == before
    # Once submitted, the copy is protected (even unselected).
    assert client.delete(f"/api/applications/{app_id}/documents/selection/resume").status_code == 204
    job_id = client.get(f"/api/applications/{app_id}").json()["job_id"]
    assert client.post("/api/applications", json={"job_id": job_id, "applied_date": "2026-11-20", "submission_confirmed": True}).status_code == 201
    r = client.delete(f"/api/applications/{app_id}/documents/{c['id']}")
    assert r.status_code == 409 and "recorded as submitted" in r.text
    assert counts(db_session) == before
    # Renaming a copy goes through PATCH /api/documents/{id}, likewise only while Preparing.
    assert client.patch(f"{URL}/{c['id']}", json={"title": "Renamed"}).status_code == 409


def test_renaming_a_copy_leaves_its_source_alone(client: TestClient) -> None:
    app_id, source, c = _draft_with_copy(client)
    r = client.patch(f"{URL}/{c['id']}", json={"title": "  Tailored for Example Co  "})
    assert r.status_code == 200 and r.json()["title"] == "Tailored for Example Co" and r.json()["versions"] == client.get(f"{URL}/{c['id']}").json()["versions"]
    assert client.get(f"{URL}/{source['id']}").json()["title"] == "Library resume"
    assert client.patch(f"{URL}/{c['id']}", json={"title": " "}).status_code == 422


def test_a_failed_copy_deletion_rolls_back(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    app_id, _, c = _draft_with_copy(client)
    before = counts(db_session)

    def fail(*_: object) -> bool:
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(storage, "delete_if_unreferenced", fail)
    with pytest.raises(RuntimeError):
        service.delete_owned(db_session, uuid.UUID(app_id), uuid.UUID(c["id"]))
    assert counts(db_session) == before


def _with_copy(engine: Engine) -> tuple[dict[str, Any], uuid.UUID, bytes]:
    """The selection tests' committed fixture plus a committed copy of its v1 with a second, unshared version."""
    f = _fixture(engine)
    extra = PDF_BYTES + f"% copy v2 {uuid.uuid4()}\n".encode()
    with Session(engine) as s:
        c = service.copy_version(s, f["app"], f["v1"])
    from app.services import documents as documents_service
    from app.services.document_validation import ValidatedDocument
    with Session(engine) as s:
        documents_service.add_version(s, c.id, filename=None, data=extra, validated=ValidatedDocument("application/pdf", 1),
                                      library_limit=10**12)
    return f, c.id, extra


def _gone(engine: Engine, document_id: uuid.UUID, data: bytes) -> tuple[bool, bool]:
    with Session(engine) as s:
        return (s.get(Document, document_id) is None,
                s.get(DocumentFile, hashlib.sha256(data).hexdigest()) is None)


def test_a_submission_racing_a_copy_deletion_wins(engine: Engine) -> None:
    f, copy_id, extra = _with_copy(engine)
    try:
        outcome = _race(engine, lambda a: a.execute(Application.__table__.update().where(Application.id == f["app"])
                                                    .values(status="applied", applied_date=date(2026, 11, 20))),
                        lambda s: service.delete_owned(s, f["app"], copy_id))
        assert "recorded as submitted" in str(outcome), outcome
        assert _gone(engine, copy_id, extra) == (False, False)
    finally:
        _cleanup(engine, f)
        _drop_file(engine, extra)


def test_a_selection_racing_a_copy_deletion_keeps_the_copy(engine: Engine) -> None:
    """The selection (holding the application lock) commits first; the deletion then sees it and refuses."""
    f, copy_id, extra = _with_copy(engine)

    def select_copy(a: Session) -> None:
        a.execute(select(Application.id).where(Application.id == f["app"]).with_for_update())
        v1 = a.scalar(select(DocumentVersion.id).where(DocumentVersion.document_id == copy_id, DocumentVersion.version_no == 1))
        a.add(ApplicationDocumentSelection(application_id=f["app"], kind="resume", document_id=copy_id, version_id=v1))
        a.flush()

    try:
        outcome = _race(engine, select_copy, lambda s: service.delete_owned(s, f["app"], copy_id))
        assert "Clear or change the selection first" in str(outcome), outcome
        assert _gone(engine, copy_id, extra) == (False, False)
    finally:
        _cleanup(engine, f)
        _drop_file(engine, extra)


def test_a_version_upload_racing_a_copy_deletion_leaves_no_orphan(engine: Engine) -> None:
    """Upload A (application share-locked, then the copy locked) adds a version; the deletion waits for it, then deletes
    the copy with every version, including A's, and their unshared bytes."""
    f, copy_id, extra = _with_copy(engine)
    newest = PDF_BYTES + f"% copy v3 {uuid.uuid4()}\n".encode()

    def upload(a: Session) -> None:
        a.execute(select(Application.id).where(Application.id == f["app"]).with_for_update(read=True))
        locked = a.scalar(select(Document).where(Document.id == copy_id).with_for_update())
        version(a, locked, file(a, newest), 3)

    try:
        outcome = _race(engine, upload, lambda s: service.delete_owned(s, f["app"], copy_id))
        assert outcome is None, outcome
        assert _gone(engine, copy_id, extra) == (True, True) and _gone(engine, copy_id, newest) == (True, True)
    finally:
        _cleanup(engine, f)
        _drop_file(engine, extra)
        _drop_file(engine, newest)


def _drop_file(engine: Engine, data: bytes) -> None:
    with Session(engine) as s:
        s.execute(delete(DocumentFile).where(DocumentFile.sha256 == hashlib.sha256(data).hexdigest()))
        s.commit()


def test_the_whole_application_document_workflow(client: TestClient, db_session: Session) -> None:
    """Stage 2C.9 end to end through the API, in order: select a library version, copy it, version and rename the copy,
    keep the selection pinned, refuse deleting it while selected, delete it once cleared, and freeze it all on submission."""
    app_id = new_draft(client)
    profile = client.get("/api/applicant-profile").json()
    library = up(client, PDF_BYTES, title="Library resume").json()
    library_v2 = add(client, library["id"], V3).json()["latest_version"]
    library_v1 = library["latest_version"]
    library_before = client.get(f"{URL}/{library['id']}").json()

    # 1. Select an exact (older) library version.
    assert pick(client, app_id, "resume", library_v1["id"]).status_code == 200
    # 2-3. Copy that exact version: version 1, same bytes, provenance recorded, not selected automatically.
    c = copy(client, app_id, library_v1["id"]).json()
    assert (c["application_id"], c["latest_version"]["version_no"], c["latest_version"]["source"]) == (app_id, 1, "copied")
    assert c["latest_version"]["copied_from_version_id"] == library_v1["id"] and c["latest_version"]["sha256"] == library_v1["sha256"]
    assert selected(client, app_id) == {"resume": library_v1["id"]}
    # 4-5. A newer version of the copy, then an explicit switch to the copy's version 1: the selection moves only when asked.
    copy_v2 = add(client, c["id"], V2).json()["latest_version"]
    assert selected(client, app_id) == {"resume": library_v1["id"]}
    assert pick(client, app_id, "resume", c["latest_version"]["id"]).status_code == 200
    assert add(client, c["id"], V3).status_code == 201  # the copy's version 3
    assert selected(client, app_id) == {"resume": c["latest_version"]["id"]}  # still the copy's version 1
    # 6. Rename the copy; the source keeps its title.
    assert client.patch(f"{URL}/{c['id']}", json={"title": "Tailored resume"}).status_code == 200
    # 7. A selected copy can't be deleted; 8. once the selection is cleared it can, keeping the library's shared bytes.
    assert client.delete(f"/api/applications/{app_id}/documents/{c['id']}").status_code == 409
    assert client.delete(f"/api/applications/{app_id}/documents/selection/resume").status_code == 204
    assert client.delete(f"/api/applications/{app_id}/documents/{c['id']}").status_code == 204
    assert db_session.get(DocumentFile, copy_v2["sha256"]) is None  # the copy's own bytes are gone
    # 9. The library document, its versions and its (shared) bytes are exactly as before.
    assert client.get(f"{URL}/{library['id']}").json() == library_before
    for v, data in ((library_v1, PDF_BYTES), (library_v2, V3)):
        assert client.get(f"{URL}/versions/{v['id']}/content").content == data
    # 10. After submission nothing about its documents can change.
    second = copy(client, app_id, library_v2["id"]).json()
    assert pick(client, app_id, "resume", second["latest_version"]["id"]).status_code == 200
    job_id = client.get(f"/api/applications/{app_id}").json()["job_id"]
    assert client.post("/api/applications", json={"job_id": job_id, "applied_date": "2026-11-20", "submission_confirmed": True}).status_code == 201
    for r in (pick(client, app_id, "resume", library_v1["id"]), copy(client, app_id, library_v1["id"]), add(client, second["id"], V2),
              client.patch(f"{URL}/{second['id']}", json={"title": "x"}), client.delete(f"/api/applications/{app_id}/documents/{second['id']}"),
              client.delete(f"/api/applications/{app_id}/documents/selection/resume")):
        assert r.status_code == 409, r.text
    assert selected(client, app_id) == {"resume": second["latest_version"]["id"]}
    assert client.get("/api/applicant-profile").json() == profile
