"""Download file names: "First_Last_Company_Resume.pdf" from My Profile's name and the owning application's company,
read at download time. Names only: stored bytes, hashes and provenance never change. Fictional data, test database only."""

import copy
import hashlib
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DocumentVersion, RenderedDocumentVersion
from app.services.documents import download_name
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_document_drafts import model, url  # noqa: F401 (fixtures)
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, up
from tests.test_resume_v5_e2e import e_draft, save  # noqa: F401 (fixture)

PDF, DOCX = "application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.mark.parametrize(("first", "last", "company", "kind", "media", "expected"), [
    ("Jordan", "Sample", "Example Co", "resume", PDF, "Jordan_Sample_Example_Co_Resume.pdf"),
    ("Jordan", "Sample", "Capital  Example One", "resume", DOCX, "Jordan_Sample_Capital_Example_One_Resume.docx"),
    ("Jordan", "Sample", "Example Co", "cover_letter", PDF, "Jordan_Sample_Example_Co_Cover_Letter.pdf"),
    ("Zoë", "O'Neil-Sample", "Exämple & Söns, Inc.", "resume", PDF, "Zoe_ONeil-Sample_Example_Sons_Inc_Resume.pdf"),
    (" Jordan ", "Sample", "../../etc/passwd", "resume", PDF, "Jordan_Sample_etc_passwd_Resume.pdf"),
    ("Jordan", "Sample", 'Evil"\r\nSet-Cookie: x=1', "resume", PDF, "Jordan_Sample_Evil_Set-Cookie_x_1_Resume.pdf"),
    ("Jordan", "Sample", None, "resume", PDF, "Jordan_Sample_Resume.pdf"),
    (None, None, "Example Co", "resume", DOCX, "Example_Co_Resume.docx"),
    ("", "  ", "日本", "resume", PDF, "Resume.pdf"),
    ("Jordan", None, None, "cover_letter", DOCX, "Jordan_Cover_Letter.docx"),
])
def test_download_name(first: Any, last: Any, company: Any, kind: str, media: str, expected: str) -> None:
    assert download_name(first, last, company, kind, media) == expected


def test_names_are_bounded_and_header_safe() -> None:
    name = download_name("A" * 200, "B" * 200, "C" * 200, "resume", PDF)
    assert name == f"{'A' * 60}_{'B' * 60}_{'C' * 60}_Resume.pdf"
    assert all(c.isascii() and c.isprintable() and c not in '"/\\;' for c in name)


def content(client: TestClient, version_id: str) -> tuple[str, bytes]:
    r = client.get(f"/api/documents/versions/{version_id}/content")
    assert r.status_code == 200, r.text
    return r.headers["content-disposition"], r.content


def made(client: TestClient, app_id: str, draft: dict, fmt: str) -> str:
    return ok(client.post(url(app_id, f"/{draft['id']}/download"), json={"version": draft["version"], "format": fmt}), 201)["version_id"]


def test_current_and_earlier_revisions_download_with_the_application_name(
        client: TestClient, db_session: Session, e_draft: tuple[str, dict]) -> None:  # noqa: F811
    app_id, draft = e_draft  # profile "Jordan Sample", application for "Example Freight"
    first_pdf, first_docx = made(client, app_id, draft, "pdf"), made(client, app_id, draft, "docx")
    c = copy.deepcopy(draft["content"])
    c["experience"][0]["bullets"][0]["text"] += " for every team"
    revised = save(client, app_id, draft, c)
    second_pdf = made(client, app_id, revised, "pdf")

    names = {v: content(client, v) for v in (first_pdf, first_docx, second_pdf)}
    assert names[first_pdf][0] == names[second_pdf][0] == 'attachment; filename="Jordan_Sample_Example_Freight_Resume.pdf"'
    assert names[first_docx][0] == 'attachment; filename="Jordan_Sample_Example_Freight_Resume.docx"'
    assert names[first_pdf][1] != names[second_pdf][1]  # the earlier revision is still its own file

    # The name is read at download time; the stored file, its hash and its provenance never change.
    stored = {v: db_session.get(DocumentVersion, uuid.UUID(v)).file_sha256 for v in names}
    fingerprints = {r.version_id: r.approval_sha256 for r in db_session.scalars(select(RenderedDocumentVersion))}
    ok(client.patch(PROFILE, json={"last_name": "Example"}))
    for v, (_, before) in names.items():
        header, after = content(client, v)
        assert header.endswith('filename="Jordan_Example_Example_Freight_Resume.' + ("docx" if v == first_docx else "pdf") + '"')
        assert after == before and hashlib.sha256(after).hexdigest() == stored[v]
    db_session.expire_all()
    assert {r.version_id: r.approval_sha256 for r in db_session.scalars(select(RenderedDocumentVersion))} == fingerprints


def test_library_documents_keep_title_names_and_application_copies_use_the_application_name(client: TestClient) -> None:
    ok(client.patch(PROFILE, json={"first_name": "Jordan", "last_name": "Sample"}))
    library = up(client, PDF_BYTES, title="Master v3 final").json()
    letter = up(client, DOCX_BYTES, kind="cover_letter", title='Letter "B" ../x').json()["latest_version"]["id"]
    second = ok(client.post(f"/api/documents/{library['id']}/versions", content=DOCX_BYTES,
                            headers={"Content-Type": "application/octet-stream"}), 201)["latest_version"]["id"]
    assert content(client, library["latest_version"]["id"])[0] == 'attachment; filename="Master-v3-final-v1.pdf"'
    assert content(client, second)[0] == 'attachment; filename="Master-v3-final-v2.docx"'
    assert content(client, letter)[0] == 'attachment; filename="Letter-B-x-v1.docx"'  # still sanitized

    # The same bytes copied into an application: that application's name, never the title or version.
    app_id = new_draft(client, "Example Freight")
    copy_ = ok(client.post(f"/api/applications/{app_id}/documents",
                           json={"source_version_id": library["latest_version"]["id"]}), 201)
    header, data = content(client, copy_["latest_version"]["id"])
    assert header == 'attachment; filename="Jordan_Sample_Example_Freight_Resume.pdf"' and data == PDF_BYTES
