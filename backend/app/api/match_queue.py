"""Automatic AI matching queue (Stage 2D.9B): status, Reassess with My Profile, one job, pause/resume, cancel, retry.
Every action only queues or changes queue state; assessments run in the background worker (local model only)."""

import uuid
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.agent.provider import build_provider
from app.config import AISettings, MatchingQueueEnv, get_ai_settings, get_matching_queue_env
from app.db import get_db
from app.models import DiscoveredJob
from app.schemas import EnqueueResult, MatchingQueueStatus
from app.services import match_queue, matching

router = APIRouter(prefix="/api/matching/queue", tags=["ai-matching"])


def get_notifier() -> Callable[[], None]:
    from app.main import match_worker

    return match_worker.notify


def enqueue_or_raise(session: Session, origin: str, env: MatchingQueueEnv, settings: AISettings, **kw: Any) -> dict[str, int]:
    try:
        counts = match_queue.enqueue(session, origin, env, settings=settings, **kw)
    except match_queue.NotLocalError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    except matching.ProfileMissingError:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Add your experience, projects or skills to My Profile before assessing jobs.") from None
    session.commit()
    return counts


@router.get("", response_model=MatchingQueueStatus)
def queue_status(session: Session = Depends(get_db), env: MatchingQueueEnv = Depends(get_matching_queue_env),
                 settings: AISettings = Depends(get_ai_settings)) -> Any:
    provider = build_provider(settings)
    return {**match_queue.progress(session, env, settings), "provider": provider.name if provider else None,
            "model": provider.model if provider else None}


@router.post("/reassess", response_model=EnqueueResult)
def reassess(session: Session = Depends(get_db), env: MatchingQueueEnv = Depends(get_matching_queue_env),
             settings: AISettings = Depends(get_ai_settings), notify: Callable[[], None] = Depends(get_notifier)) -> Any:
    """Reassess with My Profile: queues every visible job whose assessment is missing or stale. Contacts no job source."""
    counts = enqueue_or_raise(session, "reassess", env, settings)
    notify()
    return counts


@router.post("/jobs/{job_id}", response_model=EnqueueResult)
def assess_job(job_id: uuid.UUID, session: Session = Depends(get_db),
               env: MatchingQueueEnv = Depends(get_matching_queue_env), settings: AISettings = Depends(get_ai_settings),
               notify: Callable[[], None] = Depends(get_notifier)) -> Any:
    """Queues one discovered job ahead of the rest (unless its assessment is current)."""
    if session.get(DiscoveredJob, job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovered job not found")
    counts = enqueue_or_raise(session, "job", env, settings, ids=[job_id], priority=10)
    notify()
    return counts


@router.post("/pause", status_code=status.HTTP_204_NO_CONTENT)
def pause(session: Session = Depends(get_db)) -> None:
    match_queue.set_paused(session, True)


@router.post("/resume", status_code=status.HTTP_204_NO_CONTENT)
def resume(session: Session = Depends(get_db), notify: Callable[[], None] = Depends(get_notifier)) -> None:
    match_queue.set_paused(session, False)
    notify()


@router.post("/cancel")
def cancel(session: Session = Depends(get_db)) -> dict[str, int]:
    """Cancels queued assessments; one already running finishes."""
    return {"cancelled": match_queue.cancel_queued(session)}


@router.post("/retry-failed", response_model=EnqueueResult)
def retry_failed(session: Session = Depends(get_db), env: MatchingQueueEnv = Depends(get_matching_queue_env),
                 settings: AISettings = Depends(get_ai_settings), notify: Callable[[], None] = Depends(get_notifier)) -> Any:
    try:
        counts = match_queue.retry_failed(session, env, settings)
    except match_queue.NotLocalError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    except matching.ProfileMissingError:
        raise HTTPException(status.HTTP_409_CONFLICT, "Add your experience to My Profile first.") from None
    notify()
    return {**dict.fromkeys(EnqueueResult.model_fields, 0), **counts}
