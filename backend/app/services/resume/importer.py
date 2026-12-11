"""Resume import: compare parser suggestions with the saved profile (read-only), then apply a confirmed import in one
transaction. Only the selected changes are applied; nothing is deleted; values are never logged."""

import hashlib
import json
import re
import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ApplicantProfile, ApplicantProfileImport
from app.schemas import (
    ApplicantProfileUpdate, ResumeContactSuggestion, ResumeFileInfo, ResumeImportRequest, ResumeImportResult,
    ResumePreview, ResumeRecordMatch, ResumeRecordSuggestion, ResumeUnrecognized,
)
from app.services.applicant_profile import (
    COLLECTIONS, PROFILE_ID, DuplicateRecordError, _ensure_profile, get_profile, lock_profile,
)
from app.services.resume.files import ExtractedText
from app.services.resume.parser import ParsedResume, Suggestion, link_key

DATE_FIELDS = ("start_year", "start_month", "end_year", "end_month")
# Collections a resume import can fill. Projects are entered manually (no extraction yet); their text stays in the
# preview's unrecognized sections for reference.
IMPORTED = {c: COLLECTIONS[c] for c in ("links", "education", "experience", "skills")}
OPEN_FLAG = {"education": "currently_attending", "experience": "is_current"}
EMPTY: tuple[Any, ...] = (None, "", [], False)


class ImportConflict(Exception):
    """The import can't be applied as selected (e.g. the record to update was deleted). Nothing was changed."""


class ImportValidationError(Exception):
    def __init__(self, errors: list[dict[str, Any]]):
        super().__init__("invalid import")
        self.errors = errors


def norm(value: Any) -> str:
    """Comparison key for names: case, punctuation and company suffixes don't matter."""
    text = re.sub(r"[^a-z0-9+# ]+", " ", str(value or "").lower().replace("&", " and "))
    text = re.sub(r"\b(the|inc|llc|ltd|co|corp|corporation|company|univ)\b", lambda m: "university" if m.group(1) == "univ" else "", text)
    return " ".join(text.split())


def _get(record: Any, name: str) -> Any:
    return record.get(name) if isinstance(record, dict) else getattr(record, name)


def duplicate_key(collection: str, r: Any) -> tuple[Any, ...]:
    """Two records with the same key are the same record. Never just an employer or school name."""
    if collection == "links":
        return (link_key(str(_get(r, "url"))),)
    if collection == "skills":
        return (str(_get(r, "name")).strip().lower(),)
    if collection == "education":
        return norm(_get(r, "institution")), norm(_get(r, "degree")), norm(_get(r, "field_of_study")), _get(r, "end_year")
    return norm(_get(r, "employer")), norm(_get(r, "title")), _get(r, "start_year"), _get(r, "start_month")


def _probably_same(collection: str, s: dict[str, Any], r: Any) -> bool:
    if collection == "links":
        return link_key(s["url"]) == link_key(r.url) or (s["kind"] in ("linkedin", "github") and s["kind"] == r.kind)
    if collection == "skills":
        return s["name"].strip().lower() == r.name.lower()

    def both(field: str, key: Any = norm) -> bool:
        a, b = s.get(field), getattr(r, field)
        return a not in (None, "") and b not in (None, "") and key(a) == key(b)

    if collection == "education":
        return both("institution") and (both("degree") or both("field_of_study") or both("end_year", int))
    return both("employer") and (both("title") or (both("start_year", int) and s.get("start_month") == r.start_month))


def _identical(s: dict[str, Any], r: Any) -> bool:
    for name, value in s.items():
        if value in EMPTY:
            continue
        saved = getattr(r, name)
        if isinstance(value, list):
            if {norm(v) for v in value} - {norm(v) for v in saved or []}:
                return False
        elif (norm(value) if isinstance(value, str) else value) != (norm(saved) if isinstance(saved, str) else saved):
            return False
    return True


def _summary(collection: str, r: Any) -> str:
    if collection == "links":
        return r.url
    if collection == "skills":
        return f"{r.name} ({r.category})"
    if collection == "education":
        return ", ".join(x for x in (r.institution, r.degree, r.field_of_study, r.end_year and str(r.end_year)) if x)
    return f"{r.title} at {r.employer}" + (f", from {r.start_year}" if r.start_year else "")


def _same_contact(field: str, a: str, b: str | None) -> bool:
    if b is None:
        return False
    if field == "phone":
        return re.sub(r"\D", "", a) == re.sub(r"\D", "", b)
    return a.strip().lower() == b.strip().lower()


def _validation_notes(collection: str, record: dict[str, Any]) -> list[str]:
    try:
        COLLECTIONS[collection].create.model_validate(record)
    except ValidationError as exc:
        return ["Fix before importing: " + ("; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'record'}: {e['msg'].removeprefix('Value error, ')}"
            for e in exc.errors(include_input=False)))]
    return []


def build_preview(session: Session, parsed: ParsedResume, doc: ExtractedText, size: int, parser: str) -> ResumePreview:
    """Read-only: suggestions next to the saved profile. Never creates or changes anything."""
    profile = get_profile(session)

    def record(collection: str, i: int, s: Suggestion) -> ResumeRecordSuggestion:
        rows = getattr(profile, collection)
        same = next((r for r in rows if _probably_same(collection, s.value, r)), None)
        match = same and ResumeRecordMatch(id=same.id, summary=_summary(collection, same),
                                           identical=_identical(s.value, same))
        notes = s.notes + _validation_notes(collection, s.value)
        status = "needs_review" if len(notes) > len(s.notes) else s.status  # not importable as-is
        return ResumeRecordSuggestion(key=f"{collection}-{i}", record=s.value, evidence=s.evidence, section=s.section,
                                      status=status, notes=notes, match=match)

    contact = []
    for s in parsed.contact:
        existing = getattr(profile, s.field or "")
        contact.append(ResumeContactSuggestion(field=s.field, value=s.value, evidence=s.evidence, section=s.section,
                                               status=s.status, notes=s.notes, existing=existing,
                                               same=_same_contact(s.field or "", s.value, existing)))
    return ResumePreview(
        parser=parser,
        file=ResumeFileInfo(kind=doc.kind, size_bytes=size, pages=doc.pages, characters=len(doc.text)),
        text=doc.text, warnings=parsed.warnings, contact=contact,
        **{c: [record(c, i, s) for i, s in enumerate(getattr(parsed, c))] for c in IMPORTED},
        unrecognized=[ResumeUnrecognized(section=a, text=b) for a, b in parsed.unrecognized],
    )


def _fingerprint(req: ResumeImportRequest) -> str:
    body = req.model_dump(mode="json", exclude={"idempotency_key"})
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _validate(req: ResumeImportRequest) -> tuple[ApplicantProfileUpdate, dict[str, list[tuple[Any, Any]]]]:
    errors: list[dict[str, Any]] = []

    def collect(exc: ValidationError, prefix: list[Any]) -> None:
        errors.extend({"loc": [*prefix, *e["loc"]], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]}
                      for e in exc.errors(include_input=False))

    contact = ApplicantProfileUpdate()
    try:
        contact = ApplicantProfileUpdate.model_validate(req.contact)
    except ValidationError as exc:
        collect(exc, ["contact"])
    records: dict[str, list[tuple[Any, Any]]] = {c: [] for c in IMPORTED}
    for c, spec in IMPORTED.items():
        for i, item in enumerate(getattr(req, c)):
            try:
                records[c].append((item, spec.create.model_validate(item.record)))
            except ValidationError as exc:
                collect(exc, [c, i, "record"])
    if errors:
        raise ImportValidationError(errors)
    return contact, records


def _merge(collection: str, row: Any, values: dict[str, Any]) -> Any:
    """Update keeps saved values the import leaves empty. Dates (with the current flag) move together as one unit."""
    spec = COLLECTIONS[collection]
    merged = {f: getattr(row, f) for f in spec.create.model_fields}
    flag = OPEN_FLAG.get(collection)
    dated = flag is not None and any(values.get(f) not in EMPTY for f in (*DATE_FIELDS, flag))
    for name, value in values.items():
        if flag and name in (*DATE_FIELDS, flag):
            if dated:
                merged[name] = value
        elif value not in (None, "", []):
            merged[name] = value
    return spec.create.model_validate(merged)


def import_resume(session: Session, req: ResumeImportRequest) -> ResumeImportResult:
    """All or nothing. A retried request with the same key returns the first result without changing anything."""
    contact, records = _validate(req)
    fingerprint = _fingerprint(req)
    claimed = session.execute(
        insert(ApplicantProfileImport).values(key=req.idempotency_key, fingerprint=fingerprint, summary={})
        .on_conflict_do_nothing(index_elements=["key"]).returning(ApplicantProfileImport.key)
    ).scalar()
    if claimed is None:  # already imported (a concurrent first attempt is waited for by the unique key)
        done = session.execute(select(ApplicantProfileImport.fingerprint, ApplicantProfileImport.summary)
                               .where(ApplicantProfileImport.key == req.idempotency_key)).one()
        session.rollback()
        if done.fingerprint != fingerprint:
            raise ImportConflict("This import was already confirmed with different selections. Start the import again.")
        return ResumeImportResult(**done.summary, replayed=True, profile=get_profile(session))

    session.info["statement_source"] = "resume_import"  # descriptions written here become statements from the import
    try:
        lock_profile(session)
        _ensure_profile(session)
        profile = session.scalar(select(ApplicantProfile).where(ApplicantProfile.id == PROFILE_ID).with_for_update())
        # An empty value never clears a saved field: an import only adds or replaces.
        contact_values = {k: v for k, v in contact.model_dump(exclude_unset=True).items() if v is not None}
        for name, value in contact_values.items():
            setattr(profile, name, value)
        added = dict.fromkeys(IMPORTED, 0)
        updated = dict.fromkeys(IMPORTED, 0)
        skipped = dict.fromkeys(IMPORTED, 0)
        for c, spec in IMPORTED.items():
            m: Any = spec.model
            rows = {r.id: r for r in session.scalars(select(m).where(m.profile_id == PROFILE_ID).with_for_update())}
            keys = {duplicate_key(c, r) for r in rows.values()}
            position = (session.scalar(select(func.max(m.position))) or 0) if spec.ordered else 0
            for item, data in records[c]:
                values = data.model_dump(mode="json")
                if item.action == "update":
                    row = rows.get(item.target_id)
                    if row is None:
                        raise ImportConflict("A record you chose to update is no longer in your profile. Reload and "
                                             "review the import again.")
                    for name, value in _merge(c, row, values).model_dump(mode="json").items():
                        setattr(row, name, value)
                    keys.add(duplicate_key(c, row))
                    updated[c] += 1
                    continue
                key = duplicate_key(c, values)
                if key in keys:  # already in the profile, or selected twice
                    skipped[c] += 1
                    continue
                if c == "links" and values["kind"] in ("linkedin", "github") and \
                        any(r.kind == values["kind"] for r in session.scalars(select(m).where(m.profile_id == PROFILE_ID))):
                    label = "LinkedIn" if values["kind"] == "linkedin" else "GitHub"
                    raise ImportConflict(f"Your profile already has a {label} link. Choose “Update existing” for it, or skip it.")
                if spec.ordered:
                    position += 1
                    values["position"] = position
                session.add(m(id=uuid.uuid4(), profile_id=PROFILE_ID, **values))
                session.flush()
                keys.add(key)
                added[c] += 1
        summary = {"contact_fields": sorted(contact_values), "added": added, "updated": updated, "skipped_duplicates": skipped}
        session.get(ApplicantProfileImport, req.idempotency_key).summary = summary  # type: ignore[union-attr]
        session.commit()
    except IntegrityError:
        session.rollback()
        raise DuplicateRecordError("One of the selected records duplicates another; nothing was imported.") from None
    except Exception:
        session.rollback()
        raise
    finally:
        session.info.pop("statement_source", None)
    session.expire_all()
    return ResumeImportResult(**summary, replayed=False, profile=get_profile(session))
