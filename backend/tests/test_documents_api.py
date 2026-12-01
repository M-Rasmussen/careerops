"""Stage 2C.5A: document library API (upload, list, inspect, download). Synthetic documents, test database only."""

import hashlib
import threading
import uuid
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

from app.models import Application, ApplicantProfile, Document, DocumentFile, DocumentVersion
from app.services import document_storage as storage
from app.services import documents as service
from app.services.document_validation import MEDIA_TYPES, ValidatedDocument
from tests.resume_fixtures import FICTIONAL_RESUME, make_docx, make_pdf, para, resume_docx
from tests.test_resume_import import _encrypted

BASE = "http://127.0.0.1"  # a local Host header, as the browser (through the frontend proxy) and curl send
URL = f"{BASE}/api/documents"
PDF_BYTES = make_pdf([FICTIONAL_RESUME])
DOCX_BYTES = resume_docx()


def up(client: TestClient, data: bytes, *, kind: str = "resume", title: str = "My resume", filename: str | None = "Resume.pdf",
       headers: dict[str, str] | None = None, url: str = URL) -> Any:
    names = {"X-Document-Title": quote(title), **({"X-Document-Filename": quote(filename)} if filename is not None else {})}
    return client.post(url, params={"kind": kind}, content=data,
                       headers={"Content-Type": "application/octet-stream", **names, **(headers or {})})


def counts(db: Session) -> tuple[int, int, int]:
    return tuple(db.scalar(select(func.count()).select_from(t)) or 0 for t in (Document, DocumentVersion, DocumentFile))  # type: ignore[return-value]


def test_pdf_upload_creates_a_library_document_with_version_1(client: TestClient) -> None:
    r = up(client, PDF_BYTES, title="  Master   resume ", filename="C:\\Users\\someone\\Resume\x07.pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    v = body["latest_version"]
    assert (body["kind"], body["title"], body["is_master"], body["application_id"]) == ("resume", "Master resume", False, None)
    assert (v["version_no"], v["media_type"], v["size_bytes"], v["page_count"], v["source"]) == (1, "application/pdf", len(PDF_BYTES), 1, "upload")
    assert v["sha256"] == hashlib.sha256(PDF_BYTES).hexdigest() and v["original_filename"] == "Resume.pdf"
    assert body["versions"] == [v] and "content" not in r.text


def test_docx_upload_and_listing_without_bytes(client: TestClient) -> None:
    pdf = up(client, PDF_BYTES).json()
    docx = up(client, DOCX_BYTES, kind="cover_letter", title="Cover letter", filename=None).json()
    assert (docx["latest_version"]["media_type"], docx["latest_version"]["page_count"]) == (MEDIA_TYPES["docx"], None)
    listed = client.get(URL)
    # Both uploads share this test's single transaction, so they have the same timestamp: compare as a set.
    assert {d["id"] for d in listed.json()} == {docx["id"], pdf["id"]}
    assert [d["id"] for d in client.get(URL, params={"kind": "resume"}).json()] == [pdf["id"]]
    assert "versions" not in listed.json()[0] and "content" not in listed.text
    assert client.get(f"{URL}/{pdf['id']}").json()["versions"][0]["id"] == pdf["latest_version"]["id"]


def test_download_returns_the_exact_bytes_with_safe_headers(client: TestClient) -> None:
    v = up(client, PDF_BYTES, title='Résumé "final" ../../etc').json()["latest_version"]
    r = client.get(f"{URL}/versions/{v['id']}/content")
    assert r.status_code == 200 and r.content == PDF_BYTES
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == 'attachment; filename="Resume-final-etc-v1.pdf"'
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    d = up(client, DOCX_BYTES, title="Letter").json()["latest_version"]
    assert client.get(f"{URL}/versions/{d['id']}/content").headers["content-disposition"].endswith('Letter-v1.docx"')


def test_identical_bytes_are_stored_once(client: TestClient, db_session: Session) -> None:
    a, b = up(client, PDF_BYTES, title="One").json(), up(client, PDF_BYTES, title="Two").json()
    assert a["id"] != b["id"] and a["latest_version"]["sha256"] == b["latest_version"]["sha256"]
    assert counts(db_session) == (2, 2, 1)


def test_missing_documents_and_versions(client: TestClient) -> None:
    assert client.get(f"{URL}/{uuid.uuid4()}").status_code == 404
    assert client.get(f"{URL}/versions/{uuid.uuid4()}/content").status_code == 404
    assert client.get(f"{URL}/not-a-uuid").status_code == 422


def test_corrupted_bytes_are_never_served(client: TestClient, db_session: Session) -> None:
    v = up(client, PDF_BYTES).json()["latest_version"]
    db_session.execute(text("ALTER TABLE document_files DROP CONSTRAINT ck_document_files_sha256"))  # rolled back with the test
    db_session.execute(text("UPDATE document_files SET content = :c WHERE sha256 = :h"), {"c": PDF_BYTES[:-1] + b"X", "h": v["sha256"]})
    r = client.get(f"{URL}/versions/{v['id']}/content")
    assert r.status_code == 500 and "integrity check" in r.json()["detail"]


@pytest.mark.parametrize(("data", "params", "code", "message"), [
    (b"plain text pretending to be a resume", {}, 422, "Unsupported file"),
    (make_docx(para("A fictional letter long enough to be read as text."),
               content_type="application/vnd.ms-word.document.macroEnabled.main+xml"), {}, 422, "Macro-enabled"),
    (make_docx(para("A fictional letter long enough to be read as text."), extra={"../x.xml": b"x"}), {}, 422, "unsafe file paths"),
    (None, {}, 422, "password-protected"),
    (PDF_BYTES, {"kind": "portfolio"}, 422, "kind"),
    (PDF_BYTES, {"title": "   "}, 422, "title"),
    (PDF_BYTES, {"title": ""}, 422, "title"),
    (PDF_BYTES, {"title": "x" * 201}, 422, "title"),
])
def test_bad_uploads_are_rejected_and_nothing_is_created(client: TestClient, db_session: Session, data: bytes | None,
                                                         params: dict, code: int, message: str) -> None:
    r = up(client, data if data is not None else _encrypted("open-sesame"), **params)
    assert r.status_code == code, r.text
    assert message.lower() in r.text.lower()
    assert counts(db_session) == (0, 0, 0)


def test_names_travel_in_percent_encoded_headers(client: TestClient, db_session: Session) -> None:
    body = up(client, PDF_BYTES, title="Lebenslauf – Jördan", filename="Lebenslauf_Jördan.pdf").json()
    assert (body["title"], body["latest_version"]["original_filename"]) == ("Lebenslauf – Jördan", "Lebenslauf_Jördan.pdf")
    r = client.post(URL, params={"kind": "resume"}, content=PDF_BYTES,
                    headers={"Content-Type": "application/octet-stream", "X-Document-Title": "%FF%FE"})  # not UTF-8
    assert r.status_code == 422 and "percent-encode" in r.json()["detail"]
    missing = client.post(URL, params={"kind": "resume"}, content=PDF_BYTES, headers={"Content-Type": "application/octet-stream"})
    assert missing.status_code == 422 and counts(db_session) == (1, 1, 1)


def test_oversized_bodies_are_refused_without_buffering_them(client: TestClient, db_session: Session,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", "1024")
    r = up(client, PDF_BYTES + b"\0" * 4096)
    assert r.status_code == 413 and "larger than" in r.json()["detail"]
    assert counts(db_session) == (0, 0, 0)


def test_library_quota(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCUMENT_LIBRARY_MAX_BYTES", str(len(PDF_BYTES) + 100))
    assert up(client, PDF_BYTES).status_code == 201
    assert up(client, PDF_BYTES, title="Same bytes again").status_code == 201  # already stored: no extra space
    r = up(client, DOCX_BYTES, kind="cover_letter")
    assert r.status_code == 507 and "library is full" in r.json()["detail"]
    assert counts(db_session) == (2, 2, 1)  # the refused upload left nothing, and nothing was deleted to make room


def test_a_failure_after_storing_rolls_everything_back(db_session: Session) -> None:
    with pytest.raises(Exception):  # the version breaks a database rule after the bytes were stored
        service.create_document(db_session, kind="resume", title="Broken", filename=None, data=PDF_BYTES,
                                validated=ValidatedDocument("application/pdf", page_count=0), library_limit=10**9)
    assert counts(db_session) == (0, 0, 0)


def test_concurrent_uploads_cannot_exceed_the_quota(engine: Engine) -> None:
    """The second upload waits for the first's transaction, then sees its bytes and is refused. Commits, so it cleans up."""
    first, second = PDF_BYTES + b"% first upload\n", PDF_BYTES + b"% second upload\n"
    with Session(engine) as s:
        limit = storage.usage(s) + len(first)
    result: list[object] = []

    def upload_second() -> None:
        with Session(engine) as s:
            try:
                result.append(service.create_document(s, kind="resume", title="Second", filename=None, data=second,
                                                      validated=ValidatedDocument("application/pdf", 1), library_limit=limit))
            except storage.LibraryQuotaExceededError as exc:
                result.append(exc)

    try:
        with Session(engine) as a:
            stored = storage.store_within_quota(a, first, "application/pdf", limit)  # an upload in progress
            d = Document(id=uuid.uuid4(), kind="resume", title="First")
            a.add(d)
            a.flush()
            a.add(DocumentVersion(id=uuid.uuid4(), document_id=d.id, version_no=1, file_sha256=stored.sha256, source="upload"))
            a.flush()
            other = threading.Thread(target=upload_second)
            other.start()
            other.join(timeout=1.0)
            assert other.is_alive() and result == []
            a.commit()
        other.join(timeout=10)
        assert len(result) == 1 and isinstance(result[0], storage.LibraryQuotaExceededError)
    finally:
        digests = [hashlib.sha256(x).hexdigest() for x in (first, second)]
        with Session(engine) as s:
            s.execute(delete(Document).where(Document.title.in_(["First", "Second"])))
            s.execute(delete(DocumentFile).where(DocumentFile.sha256.in_(digests)))
            s.commit()


def test_cross_origin_and_rebinding_requests_are_refused(client: TestClient, db_session: Session) -> None:
    assert up(client, PDF_BYTES, headers={"Origin": "https://evil.example"}).status_code == 403
    assert up(client, PDF_BYTES, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    r = client.post(URL, params={"kind": "resume"}, content=PDF_BYTES, headers={"Content-Type": "text/plain", "X-Document-Title": "x"})
    assert r.status_code == 415  # a "simple" cross-site form/text post never reaches the upload
    rebinding = "http://evil.example:5173/api/documents"  # a hostile domain pointed at 127.0.0.1
    assert up(client, PDF_BYTES, url=rebinding, headers={"Origin": "http://evil.example:5173"}).status_code == 400
    assert client.get(rebinding).status_code == 400  # refused app-wide (test_trusted_host.py)
    assert counts(db_session) == (0, 0, 0)
    # The CareerOps page itself, through the frontend proxy (same Origin and Host), and local tools without Origin.
    proxied = up(client, PDF_BYTES, url="http://127.0.0.1:5173/api/documents",
                 headers={"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-origin"})
    assert proxied.status_code == 201 and up(client, PDF_BYTES, url="http://localhost:8001/api/documents").status_code == 201


def test_uploads_leave_applications_and_profile_untouched(client: TestClient, db_session: Session) -> None:
    client.patch("/api/applicant-profile", json={"first_name": "Jordan"})
    job = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}).json()
    draft = client.post(f"/api/jobs/{job['id']}/application-draft").json()["application"]
    before = (db_session.get(ApplicantProfile, 1).updated_at, db_session.get(Application, uuid.UUID(draft["id"])).updated_at)
    up(client, PDF_BYTES)
    db_session.expire_all()
    assert (db_session.get(ApplicantProfile, 1).updated_at, db_session.get(Application, uuid.UUID(draft["id"])).updated_at) == before
    assert client.get(f"/api/applications/{draft['id']}/applicant-info").status_code == 200
