"""Stage 2C.5B: document versions, renaming and master selection. Synthetic documents, test database only."""

import hashlib
import threading
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.models import Document, DocumentFile
from app.services import documents as service
from app.services.document_validation import ValidatedDocument
from tests.resume_fixtures import FICTIONAL_RESUME, make_pdf
from tests.test_document_library import doc, draft, file, version
from tests.test_documents_api import DOCX_BYTES, PDF_BYTES, URL, counts, up

V2 = make_pdf([[*FICTIONAL_RESUME, "Revision 2"]])
PDF = ValidatedDocument("application/pdf", 1)


def add(client: TestClient, doc_id: str, data: bytes, filename: str = "Resume-v2.pdf", **headers: str) -> Any:
    return client.post(f"{URL}/{doc_id}/versions", content=data,
                       headers={"Content-Type": "application/octet-stream", "X-Document-Filename": filename, **headers})


def patch(client: TestClient, doc_id: str, body: dict[str, Any]) -> Any:
    return client.patch(f"{URL}/{doc_id}", json=body)


def test_versions_are_numbered_in_order_and_earlier_ones_never_change(client: TestClient, db_session: Session) -> None:
    first = up(client, PDF_BYTES).json()
    v1 = first["latest_version"]
    r2 = add(client, first["id"], DOCX_BYTES, "Resume.docx")  # the type may change between versions
    assert r2.status_code == 201, r2.text
    r3 = add(client, first["id"], PDF_BYTES, "Resume-again.pdf")  # going back to earlier bytes is a new version
    assert r3.status_code == 201, r3.text
    body = r3.json()
    assert [v["version_no"] for v in body["versions"]] == [3, 2, 1] and body["latest_version"]["version_no"] == 3
    assert body["versions"][2] == v1  # version 1 untouched
    assert {k: body[k] for k in ("id", "kind", "title", "application_id", "is_master")} == \
           {k: first[k] for k in ("id", "kind", "title", "application_id", "is_master")}
    assert body["versions"][0]["sha256"] == v1["sha256"] and counts(db_session) == (1, 3, 2)  # stored once
    for v, data in zip(body["versions"], (PDF_BYTES, DOCX_BYTES, PDF_BYTES)):
        assert client.get(f"{URL}/versions/{v['id']}/content").content == data
    # The current version's bytes again: refused, nothing added.
    dup = add(client, first["id"], PDF_BYTES)
    assert (dup.status_code, dup.json()["detail"]) == (409, "This file is identical to the current version.")
    # Another document may use bytes already stored for this one (no extra copy).
    other = up(client, V2, kind="cover_letter", title="Letter").json()
    assert add(client, other["id"], DOCX_BYTES).status_code == 201
    assert counts(db_session) == (2, 5, 3)
    listed = {x["id"]: x["latest_version"]["version_no"] for x in client.get(URL).json()}
    assert listed == {first["id"]: 3, other["id"]: 2}  # the listing shows each document's latest version


def test_bad_version_uploads_change_nothing(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    d = up(client, PDF_BYTES).json()["id"]
    before = counts(db_session)
    assert add(client, str(uuid.uuid4()), V2).status_code == 404
    assert add(client, d, b"plain text, not a document").status_code == 422
    assert add(client, d, V2, **{"Content-Type": "text/plain"}).status_code == 415
    assert add(client, d, V2, **{"X-CareerOps-Request": "0"}).status_code == 403  # app-wide CSRF protection
    assert add(client, d, V2, **{"Origin": "https://evil.example"}).status_code == 403
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", "1024")
    assert add(client, d, V2).status_code == 413
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", str(10**6))
    monkeypatch.setenv("DOCUMENT_LIBRARY_MAX_BYTES", str(len(PDF_BYTES) + 10))
    assert add(client, d, V2).status_code == 507
    assert counts(db_session) == before


def test_a_failed_version_rolls_everything_back(client: TestClient, db_session: Session) -> None:
    d = uuid.UUID(up(client, PDF_BYTES).json()["id"])
    before = counts(db_session)
    with pytest.raises(Exception):  # page_count 0 breaks a database rule after the bytes were stored
        service.add_version(db_session, d, filename=None, data=V2, validated=ValidatedDocument("application/pdf", 0),
                            library_limit=10**9)
    assert counts(db_session) == before
    assert service.add_version(db_session, d, filename=None, data=V2, validated=PDF, library_limit=10**9).latest_version.version_no == 2


def _committed_docs(engine: Engine, n: int) -> tuple[list[uuid.UUID], list[bytes]]:
    blobs = [PDF_BYTES + f"% concurrency test {uuid.uuid4()}\n".encode() for _ in range(n + 2)]
    with Session(engine) as s:
        ids = [service.create_document(s, kind="resume", title="Concurrency test", filename=None, data=b, validated=PDF,
                                       library_limit=10**12).id for b in blobs[:n]]
    return ids, blobs


def _cleanup(engine: Engine, blobs: list[bytes]) -> None:
    with Session(engine) as s:
        s.execute(delete(Document).where(Document.title == "Concurrency test"))
        s.execute(delete(DocumentFile).where(DocumentFile.sha256.in_([hashlib.sha256(b).hexdigest() for b in blobs])))
        s.commit()


def test_concurrent_version_uploads_take_consecutive_numbers(engine: Engine) -> None:
    """Upload B waits while upload A (holding the document lock) adds version 2, then takes 3. Without the lock B would
    also pick 2 and fail on the unique version number. Separate connections; commits, so it cleans up."""
    [d], blobs = _committed_docs(engine, 1)
    result: list[object] = []

    def upload_b() -> None:
        with Session(engine) as s:
            try:
                result.append(service.add_version(s, d, filename=None, data=blobs[2], validated=PDF, library_limit=10**12))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    try:
        with Session(engine) as a:
            locked = a.scalar(select(Document).where(Document.id == d).with_for_update())  # upload A in progress
            version(a, locked, a.get(DocumentFile, hashlib.sha256(blobs[0]).hexdigest()), 2)
            b = threading.Thread(target=upload_b)
            b.start()
            b.join(timeout=1.0)
            assert b.is_alive() and result == []
            a.commit()
        b.join(timeout=10)
        assert [v.version_no for v in result[0].versions] == [3, 2, 1]  # type: ignore[union-attr]
    finally:
        _cleanup(engine, blobs)


def test_renaming_keeps_the_document_and_its_versions(client: TestClient) -> None:
    d = up(client, PDF_BYTES, title="Old name").json()
    r = patch(client, d["id"], {"title": "  New \n résumé  name "})
    assert r.status_code == 200 and r.json()["title"] == "New résumé name"
    assert (r.json()["id"], r.json()["versions"]) == (d["id"], d["versions"])
    assert client.get(f"{URL}/versions/{d['latest_version']['id']}/content").content == PDF_BYTES
    for bad in ({"title": "   "}, {"title": None}, {"title": "x" * 201}, {"is_master": None}, {"kind": "cover_letter"}):
        assert patch(client, d["id"], bad).status_code == 422, bad
    assert patch(client, str(uuid.uuid4()), {"title": "x"}).status_code == 404
    assert client.get(f"{URL}/{d['id']}").json()["title"] == "New résumé name"


def test_master_selection_replaces_the_previous_master_of_the_same_kind_only(client: TestClient, db_session: Session) -> None:
    a = up(client, PDF_BYTES, title="Resume A").json()
    b = up(client, V2, title="Resume B").json()
    letter = up(client, DOCX_BYTES, kind="cover_letter", title="Letter").json()
    assert not any(x["is_master"] for x in (a, b, letter))  # uploads are never the master
    assert patch(client, a["id"], {"is_master": True}).json()["is_master"] is True
    assert patch(client, letter["id"], {"is_master": True}).json()["is_master"] is True
    assert patch(client, b["id"], {"is_master": True, "title": "Resume B (main)"}).json()["is_master"] is True
    masters = {x["title"]: x["is_master"] for x in client.get(URL).json()}
    assert masters == {"Resume A": False, "Resume B (main)": True, "Letter": True}  # the letter's master is independent
    assert client.get(f"{URL}/{a['id']}").json()["versions"] == a["versions"]  # the old master keeps its versions
    assert patch(client, b["id"], {"is_master": True}).status_code == 200  # already the master: no change
    assert patch(client, b["id"], {"is_master": False}).json()["is_master"] is False
    assert db_session.scalar(select(func.count()).select_from(Document).where(Document.is_master)) == 1
    # An application's own document can't be the master.
    owned = doc(db_session, "resume", draft(db_session).id)
    version(db_session, owned, file(db_session))
    db_session.commit()  # the API shares this session; its rollback on a refusal must not undo the setup
    r = patch(client, str(owned.id), {"is_master": True})
    assert r.status_code == 409 and "Only library documents" in r.json()["detail"]
    db_session.expire_all()
    assert db_session.get(Document, owned.id).is_master is False


def test_concurrent_master_selection_ends_with_one_master(engine: Engine) -> None:
    """B's selection waits while A's is in progress, then replaces A's master. Without the lock B would trip the
    one-master-per-kind index. Separate connections; commits, so it cleans up."""
    (x, y), blobs = _committed_docs(engine, 2)
    with Session(engine) as s:  # earlier masters (the dev database is separate, but don't assume the test one is empty)
        previous = list(s.scalars(select(Document.id).where(Document.kind == "resume", Document.is_master)))
    result: list[object] = []

    def select_y() -> None:
        with Session(engine) as s:
            try:
                result.append(service.update_document(s, y, is_master=True))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

    try:
        with Session(engine) as a:
            a.execute(select(func.pg_advisory_xact_lock(service.MASTER_LOCK)))  # A's master change in progress
            a.execute(Document.__table__.update().where(Document.kind == "resume", Document.is_master).values(is_master=False))
            a.execute(Document.__table__.update().where(Document.id == x).values(is_master=True))  # y's row stays unlocked
            b = threading.Thread(target=select_y)
            b.start()
            b.join(timeout=1.0)
            assert b.is_alive() and result == []
            a.commit()
        b.join(timeout=10)
        assert getattr(result[0], "is_master", None) is True, result
        with Session(engine) as s:
            assert list(s.scalars(select(Document.id).where(Document.kind == "resume", Document.is_master))) == [y]
    finally:
        _cleanup(engine, blobs)
        with Session(engine) as s:
            s.execute(Document.__table__.update().where(Document.id.in_(previous)).values(is_master=True))
            s.commit()
