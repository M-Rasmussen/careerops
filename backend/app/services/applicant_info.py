"""Application-specific applicant information (Stage 2B): a copy of the Applicant Profile made when a draft is
started, then edited for that application only. The master profile and other applications are never changed from
here, and later profile edits reach an application only through an explicit, selective refresh. Values are personal
data: nothing here logs them or sends them anywhere."""

import uuid
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Application, ApplicationApplicantInfo, ApplicationStatus
from app.schemas import (
    ApplicantInfoComparison, ApplicantInfoRead, ApplicantInfoRefresh, ApplicantInfoUpdate, ApplicantProfileRead,
    ApplicantProfileUpdate, ApplicantSnapshot, FieldDifference, RecordDifference,
)
from app.services.applicant_profile import COLLECTIONS, completeness, get_profile

FIELDS = tuple(ApplicantProfileUpdate.model_fields)
SECTIONS = tuple(COLLECTIONS)  # links, education, experience, skills, projects


class InfoNotFoundError(Exception):
    pass


class NotEditableError(Exception):
    pass


class VersionConflictError(Exception):
    pass


class SourceGoneError(Exception):
    pass


def _values(collection: str, record: Any) -> dict[str, Any]:
    """A record's content (Create-model fields, JSON form): what is compared and copied. Excludes id/source_id."""
    spec = COLLECTIONS[collection].create
    data = record if isinstance(record, dict) else {f: getattr(record, f) for f in spec.model_fields}
    return spec.model_validate({f: data.get(f) for f in spec.model_fields}).model_dump(mode="json")


def _master(profile: ApplicantProfileRead) -> tuple[dict[str, Any], dict[str, dict[uuid.UUID, dict[str, Any]]]]:
    fields = ApplicantProfileUpdate.model_validate({f: getattr(profile, f) for f in FIELDS}).model_dump(mode="json")
    records = {c: {r.id: _values(c, r) for r in getattr(profile, c)} for c in SECTIONS}
    return fields, records


def snapshot_from_profile(profile: ApplicantProfileRead) -> ApplicantSnapshot:
    """Exactly what My Profile has (unknown stays unknown), each record remembering where it came from."""
    fields, records = _master(profile)
    return ApplicantSnapshot.model_validate({
        "profile": fields,
        **{c: [{**values, "source_id": sid} for sid, values in records[c].items()] for c in SECTIONS},
    })


def ensure_snapshot(session: Session, application: Application) -> None:
    """Creates the application's copy if it has none (idempotent; never overwrites). Caller commits, so the draft and
    its copy are saved together."""
    profile = get_profile(session)
    session.execute(
        insert(ApplicationApplicantInfo)
        .values(application_id=application.id, snapshot=snapshot_from_profile(profile).model_dump(mode="json"),
                version=1, copied_from_profile_at=profile.updated_at)
        .on_conflict_do_nothing(index_elements=["application_id"])
    )


def _read(row: ApplicationApplicantInfo, application: Application) -> ApplicantInfoRead:
    snapshot = ApplicantSnapshot.model_validate(row.snapshot)
    flat = SimpleNamespace(**snapshot.profile.model_dump(), **{c: getattr(snapshot, c) for c in SECTIONS})
    return ApplicantInfoRead(
        application_id=row.application_id, version=row.version, editable=application.status == ApplicationStatus.PREPARING,
        copied_from_profile_at=row.copied_from_profile_at, created_at=row.created_at, updated_at=row.updated_at,
        snapshot=snapshot, completeness=completeness(flat),  # type: ignore[arg-type]  # same rules as My Profile
    )


def _load(session: Session, application_id: uuid.UUID, lock: bool = False) -> tuple[ApplicationApplicantInfo, Application]:
    app_query = select(Application).where(Application.id == application_id)
    info_query = select(ApplicationApplicantInfo).where(ApplicationApplicantInfo.application_id == application_id)
    if lock:  # the application row too, so a submission can't happen in the middle of a save
        app_query, info_query = app_query.with_for_update(of=Application), info_query.with_for_update()
    application = session.scalar(app_query)
    row = session.scalar(info_query) if application else None
    if application is None or row is None:
        raise InfoNotFoundError
    return row, application


def get_info(session: Session, application_id: uuid.UUID) -> ApplicantInfoRead:
    return _read(*_load(session, application_id))


def _save(session: Session, application_id: uuid.UUID, version: int, change: Any) -> ApplicantInfoRead:
    """Applies `change(snapshot_json) -> snapshot_json` under a row lock, validates the whole result, bumps the version.
    All or nothing: any error rolls back."""
    try:
        row, application = _load(session, application_id, lock=True)
        if application.status != ApplicationStatus.PREPARING:
            raise NotEditableError
        if row.version != version:
            raise VersionConflictError
        # A stored version-1 snapshot is upgraded on save: it reads as version 2 with no projects.
        changed = change(ApplicantSnapshot.model_validate(row.snapshot).model_dump(mode="json")) | {"schema_version": 2}
        snapshot = ApplicantSnapshot.model_validate(changed)
        row.snapshot = snapshot.model_dump(mode="json")
        row.version += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(row)
    return _read(row, application)


def update_info(session: Session, application_id: uuid.UUID, data: ApplicantInfoUpdate) -> ApplicantInfoRead:
    def change(snap: dict[str, Any]) -> dict[str, Any]:
        if data.profile is not None:
            snap["profile"].update(data.profile.model_dump(mode="json", exclude_unset=True))
        for c in SECTIONS:
            records = getattr(data, c)
            if records is not None:
                snap[c] = [r.model_dump(mode="json") for r in records]
        return snap

    return _save(session, application_id, data.version, change)


def compare(session: Session, application_id: uuid.UUID) -> ApplicantInfoComparison:
    """Differences between this application's copy and My Profile now. Records are matched by `source_id`;
    records added for this application only are not compared."""
    row, _ = _load(session, application_id)
    snap = ApplicantSnapshot.model_validate(row.snapshot).model_dump(mode="json")
    fields, records = _master(get_profile(session))
    out: dict[str, Any] = {"version": row.version, "fields": [
        FieldDifference(field=f, application=snap["profile"][f], profile=fields[f]) for f in FIELDS if snap["profile"][f] != fields[f]
    ]}
    for c in SECTIONS:
        diffs: list[RecordDifference] = []
        copied = {uuid.UUID(r["source_id"]): r for r in snap[c] if r["source_id"]}
        for sid, r in copied.items():
            mine = _values(c, r)
            if sid not in records[c]:
                diffs.append(RecordDifference(source_id=sid, change="not_in_profile", application=mine, profile=None))
            elif mine != records[c][sid]:
                diffs.append(RecordDifference(source_id=sid, change="changed", application=mine, profile=records[c][sid]))
        diffs += [RecordDifference(source_id=sid, change="new", application=None, profile=values)
                  for sid, values in records[c].items() if sid not in copied]
        out[c] = diffs
    return ApplicantInfoComparison(**out)


def refresh(session: Session, application_id: uuid.UUID, req: ApplicantInfoRefresh) -> ApplicantInfoRead:
    """Copies only the selected values from My Profile. A selected record replaces its copy (keeping the copy's id and
    position), or is added if the application doesn't have it. Nothing else changes; nothing is deleted."""
    unknown = sorted(set(req.fields) - set(FIELDS))
    if unknown:
        raise ValueError(f"Unknown profile fields: {', '.join(unknown)}")
    fields, records = _master(get_profile(session))

    def change(snap: dict[str, Any]) -> dict[str, Any]:
        for f in req.fields:
            snap["profile"][f] = fields[f]
        for c in SECTIONS:
            for sid in getattr(req, c):
                if sid not in records[c]:
                    raise SourceGoneError
                mine = next((r for r in snap[c] if r["source_id"] == str(sid)), None)
                if mine is not None:
                    mine.update(records[c][sid])
                else:
                    snap[c].append({**records[c][sid], "id": str(uuid.uuid4()), "source_id": str(sid)})
        return snap

    return _save(session, application_id, req.version, change)
