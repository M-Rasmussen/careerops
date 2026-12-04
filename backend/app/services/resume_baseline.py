"""The applicant's original résumé as the baseline for résumé generation (resume-draft-v7): the text of the master
résumé in the Document Library (kind "resume", is_master), extracted with the same isolated reader as uploads. Contact
details never reach the model: the header above the first section heading is dropped, and e-mail addresses, phone
numbers, URLs and the applicant's own name are removed wherever they appear. No master résumé, or a file that can't be
read, simply means no baseline (generation works from My Profile alone)."""

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Document, DocumentVersion
from app.services import document_storage
from app.services.applicant_profile import get_profile
from app.services.resume import files

log = logging.getLogger(__name__)

MAX_BASELINE_CHARS = 12_000
SECTION = re.compile(r"^\s*(?:professional\s+)?(?:summary|profile|objective|(?:technical\s+)?skills|core\s+competencies|"
                     r"(?:professional\s+|work\s+)?experience|employment(?:\s+history)?|projects?|education|"
                     r"certifications?)\s*:?\s*$", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
URL = re.compile(r"\b(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|io|dev|net|org|app|me|ai|co)(?:/\S*)?", re.IGNORECASE)


def redact(text: str, names: list[str]) -> str:
    """Section text only (from the first section heading), without contact details or the applicant's name."""
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if SECTION.match(line)), 0)
    body = "\n".join(lines[first:])
    body = URL.sub("[link]", PHONE.sub("[phone]", EMAIL.sub("[email]", body)))
    for name in names:
        if len(name.strip()) >= 2:
            body = re.sub(rf"(?<!\w){re.escape(name.strip())}(?!\w)", "[name]", body, flags=re.IGNORECASE)
    body = re.sub(r"[ \t]+\n", "\n", re.sub(r"\n{3,}", "\n\n", body)).strip()
    return body[:MAX_BASELINE_CHARS]


def original_resume(session: Session) -> str:
    """The master résumé's text, redacted; "" when there is none or it can't be read. Read-only."""
    doc = session.scalar(select(Document).where(Document.kind == "resume", Document.is_master.is_(True)).limit(1))
    if doc is None:
        return ""
    version = session.scalar(select(DocumentVersion).where(DocumentVersion.document_id == doc.id)
                             .order_by(DocumentVersion.version_no.desc()).limit(1))
    if version is None:
        return ""
    try:
        text = files.extract_isolated(document_storage.read(session, version.file_sha256)).text
    except Exception as exc:  # an unreadable file means no baseline, never a failed generation
        log.warning("Master résumé couldn't be read for the generation baseline (%s)", type(exc).__name__)
        return ""
    p = get_profile(session)
    names = [n for n in (p.first_name, p.middle_name, p.last_name, p.preferred_name) if n]
    return redact(text, names)
