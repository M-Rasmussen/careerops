import uuid
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.provider import ModelProvider, build_provider
from app.config import AISettings, get_ai_settings
from app.db import get_db, get_session_factory
from app.agent.matching_profile import fingerprint, is_empty
from app.models import ApplicantEvidenceEntry, JobMatch
from app.schemas import AIStatus, JobMatchRead, MatchingProfileSummary, MatchRequest, ProfileRead
from app.services import match_queue
from app.services import matching as service

router = APIRouter(prefix="/api", tags=["ai-matching"])


def get_provider(settings: AISettings = Depends(get_ai_settings)) -> ModelProvider | None:
    return build_provider(settings)


@router.get("/ai/status", response_model=AIStatus)
def ai_status(
    settings: AISettings = Depends(get_ai_settings), provider: ModelProvider | None = Depends(get_provider)
) -> AIStatus:
    # Never includes the API key or base URL.
    return AIStatus(
        configured=provider is not None,
        provider=provider.name if provider else None,
        model=provider.model if provider else None,
        max_steps=settings.max_steps,
        max_runs_per_day=settings.max_runs_per_day,
    )


@router.get("/profile", response_model=ProfileRead | None)
def get_profile(session: Session = Depends(get_db)) -> ProfileRead | None:
    profile = service.get_profile(session)
    return ProfileRead.model_validate(profile) if profile else None


@router.put("/profile", status_code=status.HTTP_410_GONE)
def put_profile() -> None:
    """Retired (Stage 2D.8C): AI matching reads My Profile. The pasted text stays readable (GET) as history."""
    raise HTTPException(status_code=status.HTTP_410_GONE,
                        detail="AI matching now uses My Profile. Update your experience there.")


@router.get("/ai/matching-profile", response_model=MatchingProfileSummary)
def matching_profile_summary(session: Session = Depends(get_db)) -> MatchingProfileSummary:
    profile = service.current_profile(session)
    records = [*profile["professional_experience"], *profile["projects"]]
    return MatchingProfileSummary(
        experience=len(profile["professional_experience"]), projects=len(profile["projects"]),
        statements=sum(len(r["statements"]) for r in records), skills=len(profile["listed_skills"]),
        education=len(profile["education"]), empty=is_empty(profile),
        detailed_entries=session.scalar(select(func.count()).select_from(ApplicantEvidenceEntry)) or 0)


def _read(session: Session, matches: list[JobMatch], provider: ModelProvider | None, reused: bool = False) -> list[JobMatchRead]:
    current = fingerprint(service.current_profile(session)) if matches else ""
    postings = match_queue.posting_fingerprints(session, {m.discovered_job_id for m in matches if m.discovered_job_id})
    out = []
    for m in matches:
        state, reasons = service.freshness(m, current, (provider.name, provider.model) if provider else None, postings)
        out.append(JobMatchRead.model_validate(m).model_copy(update={
            "reused": reused, "profile_source": m.profile_source, "freshness": state, "stale_reasons": reasons,
            "evidence_sources": service.evidence_sources(m),
            "posting": {"company": d.company, "title": d.title, "location": d.location} if (d := m.discovered_job) else None}))
    return out


@router.post(
    "/matches",
    response_model=JobMatchRead,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "Existing assessment for identical inputs reused (no AI call)"}},
)
def request_match(
    payload: MatchRequest,
    response: Response,
    session: Session = Depends(get_db),
    factory: Callable[[], Session] = Depends(get_session_factory),
    settings: AISettings = Depends(get_ai_settings),
    provider: ModelProvider | None = Depends(get_provider),
) -> JobMatchRead:
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI provider is not configured. Set AI_PROVIDER, AI_MODEL, and AI_BASE_URL in .env.",
        )
    try:
        # Sync endpoint: FastAPI runs it in a worker thread, so the blocking LLM call never stalls the event loop.
        match_id, reused = service.request_match(factory, provider, settings, payload)
    except service.JobNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found") from None
    except service.ProfileMissingError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Add your experience, projects or skills to My Profile before requesting a match",
        ) from None
    except service.AlreadyRunningError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="An assessment of this job is already running. Wait for it to finish.") from None
    except service.RateLimitedError:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Daily AI analysis limit reached ({settings.max_runs_per_day} runs per 24 hours)",
        ) from None
    except service.AgentFailedError as exc:
        code = status.HTTP_504_GATEWAY_TIMEOUT if exc.error_type == "timeout" else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(
            status_code=code, detail=f"AI analysis failed: {exc.error} (run {exc.run_id} was recorded)"
        ) from None
    if reused:
        response.status_code = status.HTTP_200_OK
    match = service.get_match(session, match_id)
    assert match is not None
    return _read(session, [match], provider, reused)[0]


@router.get("/matches", response_model=list[JobMatchRead])
def list_matches(
    job_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_db),
    provider: ModelProvider | None = Depends(get_provider),
) -> list[JobMatchRead]:
    return _read(session, service.list_matches(session, job_id, limit, offset), provider)


@router.get("/matches/{match_id}", response_model=JobMatchRead)
def get_match(match_id: uuid.UUID, session: Session = Depends(get_db),
              provider: ModelProvider | None = Depends(get_provider)) -> JobMatchRead:
    match = service.get_match(session, match_id)
    if match is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Match not found")
    return _read(session, [match], provider)[0]
