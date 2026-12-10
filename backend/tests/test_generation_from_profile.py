"""Stage 2D.6B: a new resume generation reads the latest saved My Profile, captured when it starts (before any model
call), under the shared profile lock. Earlier drafts, approvals and the applications' own copies never change.
Fictional data, scripted model replies, the test database only."""

import threading
import time
import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import ApplicantProject, ApplicationApplicantInfo, DocumentDraft, ProfileStatement
from app.services import document_drafts as service
from app.services.applicant_profile import PROFILE_ID, PROFILE_LOCK
from tests.test_ai_usage import CHEAP, SETTINGS, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, info_url, ok
from tests.test_document_drafts import _cleanup, _fixture, _start, app_id, model, post, reply, url  # noqa: F401
from tests.test_resume_generation import SNAPSHOT
from tests.test_resume_v5 import V5_PROFILE_OUTPUT

PROJECT = {"name": "Sample Tracker", "description": "- Built the intake API", "technologies": ["Python"]}


def test_a_profile_edit_after_the_start_never_reaches_that_draft(client: TestClient, db_session: Session, app_id: str,  # noqa: F811
                                                                 factory: Any) -> None:  # noqa: F811
    started = service.start(db_session, SETTINGS, uuid.UUID(app_id), CHEAP.id, uuid.uuid4())  # captured now
    ok(client.post(f"{PROFILE}/projects", json=PROJECT), 201)  # edited while the generation is "in progress"
    from app.agent.provider import ScriptedProvider
    from tests.test_ai_usage import FakeCatalog
    service.run(factory, SETTINGS, started.draft.id, CHEAP.id, started.evidence, started.job,
                catalog=FakeCatalog(), provider=ScriptedProvider([reply(V5_PROFILE_OUTPUT)]))
    db_session.expire_all()
    draft = db_session.get(DocumentDraft, started.draft.id)
    assert draft.status == "ready" and draft.evidence["projects"] == []  # the evidence of the start, not of the edit


def test_an_incomplete_profile_is_explained_and_nothing_is_stored(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    from tests.test_applicant_info import new_draft
    app = new_draft(client, "Example Robotics")  # My Profile is empty: nothing to tailor
    r = post(client, app)
    assert r.status_code == 422 and "My Profile" in r.json()["detail"]
    assert db_session.scalar(select(DocumentDraft.id)) is None


def test_the_capture_waits_for_a_profile_edit_and_sees_all_of_it(engine: Engine) -> None:
    """A profile write holds the profile lock until it commits; a generation starting meanwhile waits and then sees
    the whole edit (never half of it)."""
    f = _fixture(engine)
    done: dict[str, Any] = {}
    try:
        with engine.connect() as writer:
            tx = writer.begin()
            writer.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROFILE_LOCK})
            for n in (1, 2):  # a two-part edit, not yet committed
                project_id = uuid.uuid4()
                writer.execute(ApplicantProject.__table__.insert().values(
                    id=project_id, profile_id=PROFILE_ID, position=n, name=f"Sample Project {n}", is_ongoing=False,
                    technologies=[]))
                writer.execute(ProfileStatement.__table__.insert().values(
                    id=uuid.uuid4(), profile_id=PROFILE_ID, project_id=project_id, kind="accomplishment",
                    text="Built the export job", position=1, status="active", source="profile"))
            thread = threading.Thread(target=lambda: done.update(started=_start(engine, f["app"], uuid.uuid4())))
            thread.start()
            time.sleep(0.5)
            assert "started" not in done  # waiting for the edit
            tx.commit()
        thread.join(10)
        names = [r.name for r in done["started"].evidence.projects]
        assert names[-2:] == ["Sample Project 1", "Sample Project 2"] and len(names) == len(SNAPSHOT.get("projects", [])) + 2
        with Session(engine) as s:
            info = s.scalar(select(ApplicationApplicantInfo).where(ApplicationApplicantInfo.application_id == f["app"]))
            assert info.version == 1 and info.snapshot == SNAPSHOT  # the application's own copy is untouched
    finally:
        _cleanup(engine, f)


def test_earlier_drafts_and_the_applications_copy_never_change(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    model(reply(V5_PROFILE_OUTPUT))
    first = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    info_before = ok(client.get(info_url(app_id)))
    ok(client.patch(PROFILE, json={"last_name": "Renamed"}))
    ok(client.post(f"{PROFILE}/projects", json=PROJECT), 201)
    assert ok(client.get(url(app_id, f"/{first['id']}")))["evidence"] == first["evidence"]
    assert ok(client.get(info_url(app_id))) == info_before  # never refreshed automatically
    assert first["status"] == "ready" and first["snapshot_version"] == 0
