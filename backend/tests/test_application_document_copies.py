"""Stage 2C.6B.2: copying a library document version into a Preparing application. Synthetic data, test database only."""

import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Application, Document, DocumentVersion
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
