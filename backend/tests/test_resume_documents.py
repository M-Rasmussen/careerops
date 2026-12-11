"""Stage 2D.4C: rendering an approval into an application-owned document version through the existing Document Library
(storage, quota, immutable versions, downloads). Fictional data, the test database only, no model calls."""

import copy
import io
import uuid
from collections.abc import Callable
from typing import Any

import docx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import (
    AgentRun, Application, ApplicationDocumentSelection, Document, DocumentDraftApproval, DocumentFile, DocumentVersion,
    RenderedDocumentVersion,
)
from app.services import document_drafts as service
from app.services import document_storage as storage
from app.services import resume_documents
from app.services.resume_render import render
from tests.test_applicant_info import PROFILE, info_url, new_draft, ok
from tests.test_document_drafts import GOOD, _cleanup, _parallel, generated, model, reply, url  # noqa: F401
from tests.test_document_drafts import app_id  # noqa: F401 (fixture)
from tests.test_draft_approvals import _ready, approve, edit


@pytest.fixture(autouse=True)
def _v4_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover v4 drafts (the generation default until Stage 2D.5G) with v4-shaped scripted output."""
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")


LIMIT = 250 * 1024 * 1024


def approved(client: TestClient, app: str, model: Any, output: dict = GOOD) -> tuple[dict, dict]:  # noqa: F811
    draft = generated(client, app, reply(output), model=model)
    return draft, ok(approve(client, app, draft, ack=True), 201)


def make(client: TestClient, app: str, draft: dict, approval: dict, fmt: str = "pdf", code: int = 201) -> dict:
    return ok(client.post(url(app, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": fmt}), code)


def download(client: TestClient, version_id: str) -> bytes:
    response = client.get(f"/api/documents/versions/{version_id}/content")
    assert response.status_code == 200
    return response.content


def text_of(data: bytes) -> str:
    return " ".join(" ".join(p.extract_text().replace("•", " ").split()) for p in PdfReader(io.BytesIO(data)).pages)


def counts(db: Session) -> list[int]:
    return [db.scalar(select(func.count()).select_from(t)) for t in
            (Document, DocumentVersion, DocumentFile, RenderedDocumentVersion, ApplicationDocumentSelection, AgentRun)]


def test_a_pdf_is_stored_as_this_applications_generated_document(client: TestClient, db_session: Session, app_id: str,
                                                                  model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    before = counts(db_session)
    provider = model()  # any model call from here on would show up here
    made = make(client, app_id, draft, approval)
    doc, version = made["document"], made["document"]["latest_version"]
    assert made["created"] and (made["format"], made["renderer_version"]) == ("pdf", "resume-render-v1")
    assert (doc["application_id"], doc["kind"], doc["is_master"]) == (app_id, "resume", False)
    assert (version["id"], version["version_no"], version["source"], version["media_type"]) == (
        made["version_id"], 1, "generated", "application/pdf")
    assert version["page_count"] == 1 and doc["title"] == "Generated resume, draft revision 1 (PDF)"
    data = download(client, version["id"])  # the existing, scoped download
    assert len(data) == version["size_bytes"] and data.startswith(b"%PDF")
    text = text_of(data)
    assert "Jordan Sample" in text and "Maintained Python APIs" in text and "Fictional Analytics Co." in text
    assert "X1.1" not in text and "jordan.sample@example.com" in text
    row = db_session.get(RenderedDocumentVersion, uuid.UUID(version["id"]))
    assert (str(row.approval_id), str(row.draft_id), row.draft_version, row.format) == (approval["id"], draft["id"], 1, "pdf")
    # One document, version, file and provenance row more; no selection, no model call; nothing selected or mastered.
    assert counts(db_session) == [before[0] + 1, before[1] + 1, before[2] + 1, before[3] + 1, before[4], before[5]]
    assert provider.calls == []
    assert ok(client.get(f"/api/applications/{app_id}/documents"))["selections"] == []
    assert not db_session.scalar(select(func.count()).select_from(Document).where(Document.is_master))
    listed = ok(client.get(url(app_id, f"/{draft['id']}")))["approvals"][0]["documents"]
    assert [(d["format"], d["version_id"]) for d in listed] == [("pdf", version["id"])]


def test_a_docx_is_an_editable_document_with_the_approved_bullets(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    made = make(client, app_id, draft, approval, "docx")
    assert made["document"]["latest_version"]["media_type"].endswith("wordprocessingml.document")
    parsed = docx.Document(io.BytesIO(download(client, made["version_id"])))
    assert [p.text for p in parsed.paragraphs if p.style.name == "List Bullet"] == ["Maintained Python APIs", "Maintained APIs"]


def test_repeating_a_request_returns_the_same_document(client: TestClient, db_session: Session, app_id: str,
                                                       model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    first = make(client, app_id, draft, approval)
    before = counts(db_session)
    second = make(client, app_id, draft, approval, code=200)
    assert not second["created"] and second["version_id"] == first["version_id"]
    assert second["document"]["id"] == first["document"]["id"] and counts(db_session) == before
    pdf_and_docx = make(client, app_id, draft, approval, "docx")  # another format is another document
    assert pdf_and_docx["created"] and pdf_and_docx["document"]["id"] != first["document"]["id"]


def test_the_approval_is_the_only_source(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft, first = approved(client, app_id, model)
    # Everything mutable changes after approval: the draft, the application's applicant info and My Profile.
    edited = edit(client, app_id, draft, "Maintained and documented Python APIs")
    info = ok(client.get(info_url(app_id)))
    ok(client.patch(info_url(app_id), json={"version": info["version"], "profile": {"first_name": "Changed"}}))
    ok(client.patch(PROFILE, json={"last_name": "AlsoChanged"}))
    second = ok(approve(client, app_id, edited, ack=True), 201)
    old = text_of(download(client, make(client, app_id, draft, first)["version_id"]))
    new = text_of(download(client, make(client, app_id, draft, second)["version_id"]))
    assert "Jordan Sample" in old and "Maintained Python APIs" in old and "documented" not in old  # frozen at approval 1
    # Since 2D.6B the header of a new approval comes from My Profile; the application's own copy is no longer used.
    assert "Jordan AlsoChanged" in new and "Maintained and documented Python APIs" in new and "Changed Sample" not in new
    stored = db_session.get(DocumentDraftApproval, uuid.UUID(first["id"]))
    assert download(client, make(client, app_id, draft, first, code=200)["version_id"]) == render(
        "pdf", stored.resume, stored.contact)  # exactly the renderer applied to the frozen row, nothing else


def test_rendering_again_after_deleting_the_copy_gives_identical_bytes(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    first = make(client, app_id, draft, approval, "docx")
    original = download(client, first["version_id"])
    assert client.delete(f"/api/applications/{app_id}/documents/{first['document']['id']}").status_code == 204
    again = make(client, app_id, draft, approval, "docx")  # its provenance went with it: a new rendering is allowed
    assert again["created"] and download(client, again["version_id"]) == original
    assert again["document"]["latest_version"]["sha256"] == first["document"]["latest_version"]["sha256"]


def test_requests_are_scoped_validated_and_protected(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    other = new_draft(client, "Another Fictional Co")
    path = f"/{draft['id']}/approvals/{approval['id']}/documents"
    assert client.post(url(other, path), json={"format": "pdf"}).status_code == 404  # another application
    assert client.post(url(app_id, f"/{uuid.uuid4()}/approvals/{approval['id']}/documents"), json={"format": "pdf"}).status_code == 404
    assert client.post(url(app_id, f"/{draft['id']}/approvals/{uuid.uuid4()}/documents"), json={"format": "pdf"}).status_code == 404
    assert client.post(url(app_id, path), json={"format": "html"}).status_code == 422
    assert client.post(url(app_id, path), json={"format": "pdf", "text": "anything"}).status_code == 422  # no free text
    assert client.post(url(app_id, path), json={"format": "pdf"}, headers={"X-CareerOps-Request": ""}).status_code == 403


def test_a_submitted_application_gets_no_new_document(client: TestClient, db_session: Session, app_id: str,
                                                      model: Any) -> None:  # noqa: F811
    draft, approval = approved(client, app_id, model)
    db_session.execute(update(Application).where(Application.id == uuid.UUID(app_id))
                       .values(status="applied", applied_date=func.current_date()))
    before = counts(db_session)
    refused = client.post(url(app_id, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": "pdf"})
    assert refused.status_code == 409 and "submitted" in refused.json()["detail"] and counts(db_session) == before


def test_characters_the_pdf_font_lacks_refuse_the_pdf_only(client: TestClient, db_session: Session, app_id: str,
                                                            model: Any) -> None:  # noqa: F811
    output = copy.deepcopy(GOOD)
    output["experience"][0]["bullets"][0]["text"] = "Maintained Python APIs 中文"
    draft, approval = approved(client, app_id, model, output)
    assert make(client, app_id, draft, approval, "docx")["created"]
    before = counts(db_session)
    refused = client.post(url(app_id, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": "pdf"})
    assert refused.status_code == 422 and "Create a DOCX instead" in refused.json()["detail"] and counts(db_session) == before


# --- Service level: quota, failures, concurrency, provenance ---


def test_the_library_quota_applies_and_nothing_is_left_behind(engine: Engine) -> None:
    f, draft_id, approval_id = _approved(engine)
    try:
        with Session(engine) as s:
            before = counts(s)
            with pytest.raises(storage.LibraryQuotaExceededError):
                resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "pdf", library_limit=1000)
        with Session(engine) as s:
            assert counts(s) == before
    finally:
        _drop(engine, f)


def test_a_failure_after_storing_rolls_everything_back(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    f, draft_id, approval_id = _approved(engine)
    monkeypatch.setattr(resume_documents.resume_render, "RENDERER_VERSION", "x" * 41)  # too long for its column: fails on insert
    try:
        with Session(engine) as s:
            before = counts(s)
            with pytest.raises(DBAPIError):
                resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "pdf", LIMIT)
        with Session(engine) as s:
            assert counts(s) == before  # no file, document, version or provenance row survives
    finally:
        _drop(engine, f)


def test_simultaneous_requests_store_one_document(engine: Engine) -> None:
    f, draft_id, approval_id = _approved(engine)

    def act(i: int) -> Any:
        with Session(engine, expire_on_commit=False) as s:
            return resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "pdf", LIMIT)
    try:
        results = _parallel(4, act)
        assert all(isinstance(r, resume_documents.Created) for r in results), results
        assert sum(r.created for r in results) == 1 and len({r.version_id for r in results}) == 1
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(RenderedDocumentVersion)
                            .where(RenderedDocumentVersion.approval_id == approval_id)) == 1
            assert s.scalar(select(func.count()).select_from(Document).where(Document.application_id == f["app"])) == 1
    finally:
        _drop(engine, f)


def test_provenance_survives_deleting_the_application_and_never_changes(engine: Engine) -> None:
    f, draft_id, approval_id = _approved(engine)
    with Session(engine, expire_on_commit=False) as s:
        made = resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "docx", LIMIT)
    with Session(engine) as s:
        with pytest.raises(DBAPIError, match="immutable"):
            s.execute(update(RenderedDocumentVersion).where(RenderedDocumentVersion.version_id == made.version_id)
                      .values(format="pdf"))
    from app.services import documents
    with Session(engine) as s:
        documents.release_application_documents(s, f["app"], "keep")  # the application is deleted, its copy kept
        s.commit()
    _cleanup(engine, f)
    with Session(engine) as s:
        try:
            row = s.get(RenderedDocumentVersion, made.version_id)
            assert row is not None and row.approval_id == approval_id  # still says where it came from
            assert s.get(DocumentDraftApproval, approval_id) is None  # although the approval went with its draft
            assert s.get(Document, made.document.id).application_id is None  # now a library document
        finally:
            documents.delete_document(s, made.document.id)


def _drop(engine: Engine, f: dict[str, Any]) -> None:
    """Deletes the fixture application with its own documents (the existing release path), then the rest."""
    from app.services import documents
    with Session(engine) as s:
        documents.release_application_documents(s, f["app"], "delete")
        s.commit()
    _cleanup(engine, f)


def _approved(engine: Engine) -> tuple[dict[str, Any], uuid.UUID, uuid.UUID]:
    from app.services import document_drafts
    f, draft_id = _ready(engine)
    with Session(engine, expire_on_commit=False) as s:
        approval = document_drafts.approve(s, f["app"], draft_id, 1, acknowledge_warnings=True).approval
    return f, draft_id, approval.id
