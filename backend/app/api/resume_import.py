"""Resume import API (/api/applicant-profile/resume). Local only: the file is read in memory by a local parser (no AI,
no external service, no network), never stored, and its contents are never logged. Previewing changes nothing;
only POST /import writes, with exactly the selections the user confirmed."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_resume_max_bytes
from app.db import get_db
from app.schemas import ResumeImportRequest, ResumeImportResult, ResumePreview
from app.services.applicant_profile import DuplicateRecordError
from app.services.resume import files, importer
from app.services.resume.parser import RuleBasedParser

router = APIRouter(prefix="/api/applicant-profile/resume", tags=["applicant profile"])


async def _read_upload(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) <= limit:
            data += chunk
        # Past the limit the rest is read and discarded (memory stays bounded): answering before the upload finishes
        # breaks the pipe in the dev/preview proxy, which then reports a bare 500 instead of this message.
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE,
                            f"The file is larger than {limit / (1024 * 1024):.0f} MB. Upload a smaller PDF or DOCX.")
    return bytes(data)


@router.post("/preview", response_model=ResumePreview)
async def preview_resume(request: Request, session: Session = Depends(get_db)) -> ResumePreview:
    """Body: the raw PDF or DOCX bytes (the type is detected from the content). Returns suggestions only."""
    data = await _read_upload(request, get_resume_max_bytes())
    try:
        doc = await run_in_threadpool(files.extract_isolated, data)
    except files.ResumeFileError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    parser = RuleBasedParser()
    parsed = parser.parse(doc)
    return await run_in_threadpool(importer.build_preview, session, parsed, doc, len(data), parser.name)


@router.post("/import", response_model=ResumeImportResult)
def import_resume(payload: ResumeImportRequest, session: Session = Depends(get_db)) -> ResumeImportResult:
    """Applies the confirmed selections in one transaction (all or nothing). Retrying with the same idempotency_key
    returns the first result instead of importing again."""
    try:
        return importer.import_resume(session, payload)
    except importer.ImportValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.errors) from None
    except ValidationError as exc:  # an "update" whose merged record is invalid
        detail = [{"loc": ["body", *e["loc"]], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]}
                  for e in exc.errors(include_input=False)]
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail) from None
    except (importer.ImportConflict, DuplicateRecordError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
