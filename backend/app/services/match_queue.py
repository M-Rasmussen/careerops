"""Automatic AI experience matching of discovered jobs (Stage 2D.9B): a durable PostgreSQL queue (`match_tasks`).

What gets assessed: every *visible* discovered job (active generation, a vacancy, not closed, one row per posting
identity `coalesce(duplicate_of_id, id)`), saved or not, whatever its preference fit. A posting whose description is
too short is reported as "insufficient" without a model call. Assessments and tasks are filed under the identity row.

Enqueueing (Run discovery, Reassess with My Profile, a single job) queues only jobs without a *current* assessment
(same My Profile evidence, posting, instructions and model) and without a task already waiting; at most one queued and
one running task per job (partial unique indexes, ON CONFLICT DO NOTHING), so concurrent clicks never duplicate work.
Within one action, jobs that match preferences go first, then newest; across actions the queue is first in, first out,
so nothing is starved.

Processing (`run_next`, called by the worker thread): claim under an advisory lock (pause switch, model outage, global
concurrency, daily limit), then the same three phases as AI matching: a short transaction captures My Profile and the
posting, the model runs with no transaction open, a short transaction stores the result and settles the task. A task
left running past the lease is requeued (or failed after max attempts); a worker that lost its lease stores nothing.
Local models only: `is_local` refuses any endpoint that isn't on this machine or its private network.
"""

import ipaddress
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import and_, case, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.agent.matching_profile import fingerprint, is_empty
from app.agent.orchestrator import PROMPT_VERSION, run_agent
from app.agent.provider import ModelProvider
from app.config import AISettings, MatchingQueueEnv, get_ai_settings, get_matching_queue_env
from app.models import AgentRun, DiscoveredJob, JobMatch, MatchingQueueState, MatchTask
from app.schemas import MAX_JOB_DESCRIPTION_CHARS
from app.services import discovery, matching

log = logging.getLogger(__name__)

QUEUE_LOCK = 4_041_004  # serializes claims (global concurrency, recovery)
MIN_DESCRIPTION_CHARS = 200  # shorter postings can't support an evidence-based assessment
OUTAGE_ERRORS = {"provider_unreachable", "provider_connection_error"}  # the model isn't there: pause, don't count
INSERT_CHUNK = 1000
D = DiscoveredJob


class NotLocalError(Exception):
    """Automatic matching needs a configured local model."""


# --- What a posting is, and what the model sees -------------------------------------------------------------------


def identity(d: Any = D) -> Any:
    return func.coalesce(d.duplicate_of_id, d.id)


def posting_fingerprint(d: Any = D) -> Any:
    """SHA-256 of exactly the posting fields the model sees (computed in SQL, so listing thousands needs no reads)."""
    text = func.concat_ws("\x1f", "posting-v1", d.company, d.title, func.coalesce(d.location, ""),
                          func.coalesce(d.workplace_type, ""), func.coalesce(d.description, ""))
    return func.encode(func.sha256(func.convert_to(text, "UTF8")), "hex")


def thin(d: Any = D) -> Any:
    return func.length(func.btrim(func.coalesce(d.description, ""))) < MIN_DESCRIPTION_CHARS


def visible() -> list[Any]:
    """Shown in Job Discovery, one row per posting identity (`discovery._first_appearance`)."""
    return [D.generation == discovery.ACTIVE_GENERATION, D.non_vacancy_reason.is_(None), D.closed_at.is_(None),
            discovery._first_appearance()]


def posting_snapshot(d: DiscoveredJob, ident: uuid.UUID) -> dict[str, Any]:
    return {"id": str(ident), "company": d.company, "title": d.title, "location": d.location,
            "workplace_type": d.workplace_type}


def posting_fingerprints(session: Session, identities: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The current fingerprint of each visible posting (for `matching.freshness`)."""
    if not identities:
        return {}
    return dict(session.execute(select(identity(), posting_fingerprint()).where(*visible(), identity().in_(identities))).all())


def is_local(base_url: str) -> bool:
    host = (urlsplit(base_url).hostname or "").lower()
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") or "." not in host:  # a Docker service name, e.g. "ollama"
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def local_ready(settings: AISettings) -> str | None:
    """None when automatic matching can run, else why not (shown as is)."""
    if not settings.configured:
        return "AI matching isn't configured (AI_PROVIDER, AI_MODEL, AI_BASE_URL)."
    if not is_local(settings.base_url):
        return "Automatic matching uses only a local model; the configured AI endpoint isn't local."
    return None


# --- Assessment state per posting (read-only) ---------------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """What a current assessment must have seen."""

    profile_fp: str
    model: tuple[str, str] | None

    @classmethod
    def now(cls, session: Session, settings: AISettings | None = None) -> "Inputs":
        return cls(fingerprint(matching.current_profile(session)), matching.configured_model(settings or get_ai_settings()))


def latest_match() -> Any:
    m = JobMatch
    return (select(m.id.label("match_id"), m.classification, m.overall_match,
                   m.assessment["recommendation"].astext.label("recommendation"),
                   m.profile_fingerprint, m.job_fingerprint, m.prompt_version, AgentRun.provider, AgentRun.model,
                   m.created_at.label("assessed_at"))
            .join(AgentRun, AgentRun.id == m.run_id).where(m.discovered_job_id == identity())
            .order_by(m.created_at.desc(), m.id.desc()).limit(1).lateral("lm"))


def latest_task() -> Any:
    """The running task, else the queued one, else the latest."""
    t = MatchTask
    return (select(t.status.label("task_status"), t.error_type, t.run_after, t.attempts, t.created_at.label("task_at"))
            .where(t.discovered_job_id == identity())
            .order_by(case((t.status == "running", 0), (t.status == "queued", 1), else_=2), t.created_at.desc(), t.id.desc())
            .limit(1).lateral("lt"))


def is_current(lm: Any, inputs: Inputs) -> Any:
    same = [lm.c.match_id.is_not(None), lm.c.profile_fingerprint == inputs.profile_fp,
            lm.c.job_fingerprint == posting_fingerprint(), lm.c.prompt_version == PROMPT_VERSION]
    if inputs.model is not None:
        same += [lm.c.provider == inputs.model[0], lm.c.model == inputs.model[1]]
    return and_(*same)


def state(lm: Any, lt: Any, inputs: Inputs) -> Any:
    """running | queued | current | failed | stale | insufficient | not_evaluated. An active task wins (the previous
    result stays readable); a failed attempt after the latest result shows as failed."""
    return case(
        (lt.c.task_status == "running", "running"),
        (lt.c.task_status == "queued", "queued"),
        (is_current(lm, inputs), "current"),
        (and_(lt.c.task_status == "failed", or_(lm.c.match_id.is_(None), lt.c.task_at > lm.c.assessed_at)), "failed"),
        (lm.c.match_id.is_not(None), "stale"),
        (thin(), "insufficient"),
        else_="not_evaluated",
    )


def with_state(stmt: Any, inputs: Inputs) -> tuple[Any, Any, Any, Any]:
    """Adds the latest assessment and task of each row's posting: (statement, lm, lt, state expression)."""
    lm, lt = latest_match(), latest_task()
    return stmt.outerjoin(lm, true()).outerjoin(lt, true()), lm, lt, state(lm, lt, inputs)


# --- Enqueueing ---------------------------------------------------------------------------------------------------


def enqueue(session: Session, origin: str, env: MatchingQueueEnv, ids: list[uuid.UUID] | None = None,
            priority: int = 0, settings: AISettings | None = None) -> dict[str, int]:
    """Queues every visible posting (or only `ids`, discovered job ids) that has no current assessment and no waiting
    task. Never runs a model and never changes an assessment. Caller commits. Raises NotLocalError,
    matching.ProfileMissingError."""
    settings = settings or get_ai_settings()
    if (why := local_ready(settings)) is not None:
        raise NotLocalError(why)
    profile = matching.current_profile(session)
    if is_empty(profile):
        raise matching.ProfileMissingError
    inputs = Inputs(fingerprint(profile), matching.configured_model(settings))
    stmt, lm, lt, st = with_state(select(identity().label("identity")).select_from(D), inputs)
    stmt = stmt.add_columns(st.label("state")).where(*visible())
    if ids is not None:
        stmt = stmt.where(or_(D.id.in_(ids), identity().in_(ids)))
    rows = session.execute(stmt.order_by(case((D.filter_result == "match", 0), (D.filter_result == "unknown", 1), else_=2),
                                         D.first_seen_at.desc(), D.id)).all()
    counts = dict.fromkeys(("eligible", "queued", "already_queued", "current", "insufficient", "deferred"), 0)
    counts["eligible"] = len(rows)
    todo: list[uuid.UUID] = []
    for ident, s in rows:
        if s == "current":
            counts["current"] += 1
        elif s == "insufficient":
            counts["insufficient"] += 1
        elif s == "queued":
            counts["already_queued"] += 1
        else:  # not evaluated, stale, failed, or running with possibly older inputs (reused if they were the same)
            todo.append(ident)
    counts["deferred"] = max(0, len(todo) - env.max_enqueue)
    now = datetime.now(timezone.utc)
    for start in range(0, min(len(todo), env.max_enqueue), INSERT_CHUNK):
        chunk = todo[start:min(start + INSERT_CHUNK, env.max_enqueue)]
        values = [{"id": uuid.uuid4(), "discovered_job_id": i, "status": "queued", "origin": origin, "priority": priority,
                   "attempts": 0, "run_after": now + timedelta(microseconds=start + n)} for n, i in enumerate(chunk)]
        inserted = session.execute(pg_insert(MatchTask).values(values).on_conflict_do_nothing().returning(MatchTask.id)).all()
        counts["queued"] += len(inserted)
        counts["already_queued"] += len(chunk) - len(inserted)  # queued meanwhile by a concurrent action
    return counts


def enqueue_quietly(session: Session, origin: str, env: MatchingQueueEnv | None = None,
                    settings: AISettings | None = None) -> tuple[dict[str, int] | None, str | None]:
    """For Run discovery: queue matching if it can run, never failing the discovery itself. (counts, None) or
    (None, why not). A savepoint keeps the caller's transaction usable either way; the caller commits."""
    settings = settings or get_ai_settings()
    if not settings.configured:
        return None, None  # AI matching isn't set up: nothing to say on every run
    try:
        with session.begin_nested():
            return enqueue(session, origin, env or get_matching_queue_env(), settings=settings), None
    except NotLocalError as exc:
        return None, str(exc)
    except matching.ProfileMissingError:
        return None, "My Profile has no experience, projects or skills yet."
    except Exception:
        log.exception("Queueing experience matching failed")
        return None, "Experience matching couldn't be queued (unexpected error)."


# --- Queue control ------------------------------------------------------------------------------------------------


def queue_state(session: Session, lock: bool = False) -> MatchingQueueState:
    """The state row; created on first write (lock=True). A read before then sees the defaults (not added)."""
    if not lock:
        return session.get(MatchingQueueState, 1) or MatchingQueueState(id=1, paused=False, outages=0)
    session.execute(pg_insert(MatchingQueueState).values(id=1, paused=False, outages=0).on_conflict_do_nothing())
    return session.get_one(MatchingQueueState, 1, with_for_update=True, populate_existing=True)


def set_paused(session: Session, paused: bool) -> None:
    queue_state(session, lock=True).paused = paused
    session.commit()


def cancel_queued(session: Session) -> int:
    """Cancels every waiting task; a running assessment finishes (its result is kept)."""
    n = session.execute(update(MatchTask).where(MatchTask.status == "queued")
                        .values(status="cancelled", finished_at=func.now())).rowcount
    session.commit()
    return n or 0


def retry_failed(session: Session, env: MatchingQueueEnv, settings: AISettings | None = None) -> dict[str, int]:
    """Queues again the visible postings whose latest attempt failed (a fresh set of attempts)."""
    inputs = Inputs.now(session, settings)
    stmt, _, _, st = with_state(select(D.id).select_from(D), inputs)
    failed = list(session.scalars(stmt.where(*visible(), st == "failed")))
    counts = enqueue(session, "retry", env, failed, settings=settings) if failed else {"queued": 0}
    session.commit()
    return counts


# --- Processing ---------------------------------------------------------------------------------------------------


def lease(settings: AISettings) -> timedelta:
    return matching.running_window(settings)


def _recover(session: Session, env: MatchingQueueEnv, settings: AISettings, now: datetime) -> None:
    """Tasks left running past the lease (a crashed or stuck worker): queued again, or failed when out of attempts or
    when the job is already queued again."""
    expired = and_(MatchTask.status == "running", MatchTask.locked_at < now - lease(settings))
    other = MatchTask.__table__.alias("other")
    has_queued = select(other.c.id).where(other.c.status == "queued",
                                          other.c.discovered_job_id == MatchTask.discovered_job_id).exists()
    session.execute(update(MatchTask).where(expired, or_(MatchTask.attempts >= env.max_attempts, has_queued))
                    .values(status="failed", error_type="interrupted", locked_at=None, finished_at=now))
    session.execute(update(MatchTask).where(expired).values(status="queued", locked_at=None, run_after=now))


def idle_reason(session: Session, env: MatchingQueueEnv, settings: AISettings, now: datetime | None = None) -> str | None:
    """Why the worker won't start an assessment now (paused / model unavailable / daily limit / not local), or None."""
    now = now or datetime.now(timezone.utc)
    if local_ready(settings) is not None:
        return "not_local"
    st = queue_state(session)
    if st.paused:
        return "paused"
    if st.provider_unavailable_until and st.provider_unavailable_until > now:
        return "provider_unavailable"
    if matching.runs_today(session) >= settings.max_runs_per_day:
        return "daily_limit"
    return None


def _claim(session: Session, env: MatchingQueueEnv, settings: AISettings) -> tuple[uuid.UUID, uuid.UUID, datetime] | None:
    now = datetime.now(timezone.utc)
    session.execute(select(func.pg_advisory_xact_lock(QUEUE_LOCK)))
    _recover(session, env, settings, now)
    if idle_reason(session, env, settings, now) is not None:
        session.commit()
        return None
    running = session.scalar(select(func.count()).select_from(MatchTask).where(MatchTask.status == "running")) or 0
    if running >= env.concurrency:  # across every process: the lock makes count-then-claim atomic
        session.commit()
        return None
    other = MatchTask.__table__.alias("other")
    busy = select(other.c.id).where(other.c.status == "running", other.c.discovered_job_id == MatchTask.discovered_job_id).exists()
    task = session.scalar(select(MatchTask).where(MatchTask.status == "queued", MatchTask.run_after <= now, ~busy)
                          .order_by(MatchTask.priority.desc(), MatchTask.run_after, MatchTask.created_at, MatchTask.id)
                          .limit(1).with_for_update(skip_locked=True))
    if task is None:
        session.commit()
        return None
    task.status, task.locked_at, task.attempts = "running", now, task.attempts + 1
    claimed = (task.id, task.discovered_job_id, now)
    session.commit()
    return claimed


def _owned(session: Session, task_id: uuid.UUID, token: datetime) -> MatchTask | None:
    task = session.get(MatchTask, task_id, with_for_update=True)
    return task if task is not None and task.status == "running" and task.locked_at == token else None


def _settle(session: Session, task: MatchTask, env: MatchingQueueEnv, *, outcome: str | None = None,
            match_id: uuid.UUID | None = None, error_type: str | None = None, retry_in: timedelta | None = None,
            count_attempt: bool = True) -> None:
    now = datetime.now(timezone.utc)
    task.locked_at, task.error_type = None, error_type
    if not count_attempt:
        task.attempts = max(0, task.attempts - 1)
    if error_type is None:
        task.status, task.outcome, task.match_id, task.finished_at = "done", outcome, match_id, now
    elif retry_in is not None and (not count_attempt or task.attempts < env.max_attempts):
        task.status, task.run_after = "queued", now + retry_in
    else:
        task.status, task.finished_at = "failed", now


def _outage(session: Session, env: MatchingQueueEnv, error_type: str | None) -> timedelta:
    """Records a model outage: the whole queue waits (doubling, at most an hour) instead of retrying every job."""
    st = queue_state(session, lock=True)
    st.outages += 1
    wait = timedelta(seconds=min(env.outage_backoff_seconds * 2 ** (st.outages - 1), 3600))
    st.provider_unavailable_until, st.provider_error_type = datetime.now(timezone.utc) + wait, error_type
    return wait


def _healthy(session: Session) -> None:
    st = queue_state(session, lock=True)
    if st.outages or st.provider_unavailable_until:
        st.outages, st.provider_unavailable_until, st.provider_error_type = 0, None, None


def run_next(factory: Callable[[], Session], provider: ModelProvider, settings: AISettings,
             env: MatchingQueueEnv) -> dict[str, Any] | None:
    """Claims and processes one task; None when there's nothing to do (or the queue may not run now)."""
    with factory() as session:
        claimed = _claim(session, env, settings)
    if claimed is None:
        return None
    task_id, ident, token = claimed
    try:
        return _process(factory, provider, settings, env, task_id, ident, token)
    except Exception:  # never lose the task: count the attempt and retry later
        log.exception("Matching task %s failed unexpectedly", task_id)
        with factory() as session, session.begin():
            if (task := _owned(session, task_id, token)) is not None:
                _settle(session, task, env, error_type="internal_error",
                        retry_in=timedelta(seconds=env.retry_base_seconds * 2 ** (task.attempts - 1)))
        return {"task_id": task_id, "result": "internal_error"}


def _process(factory: Callable[[], Session], provider: ModelProvider, settings: AISettings, env: MatchingQueueEnv,
             task_id: uuid.UUID, ident: uuid.UUID, token: datetime) -> dict[str, Any]:
    # 1. One short transaction: the posting and My Profile now, reuse, the daily limit, the 'running' run.
    with factory() as session, session.begin():
        task = _owned(session, task_id, token)
        if task is None:
            return {"task_id": task_id, "result": "superseded"}
        row = session.execute(select(D, posting_fingerprint()).where(*visible(), identity() == ident)).first()
        skip = "not_listed" if row is None else "thin_description" if len((row[0].description or "").strip()) < MIN_DESCRIPTION_CHARS else None
        profile = matching.current_profile(session) if skip is None else {}
        if skip is None and is_empty(profile):
            skip = "profile_empty"
        if skip is not None:
            _settle(session, task, env, outcome=f"skipped:{skip}")
            return {"task_id": task_id, "result": f"skipped:{skip}"}
        posting, posting_fp = row  # type: ignore[misc]
        subject = matching.Subject(posting_snapshot(posting, ident), (posting.description or "")[:MAX_JOB_DESCRIPTION_CHARS],
                                   posting_fp, discovered_job_id=ident)
        ctx, digest = matching.context(subject, profile, provider, settings)
        if (existing := matching.existing_match(session, digest)) is not None:
            _settle(session, task, env, outcome="reused", match_id=existing)
            return {"task_id": task_id, "result": "reused", "match_id": existing}
        try:
            run_id = matching.start_run(session, settings, provider, subject)
        except matching.RateLimitedError:  # not this job's fault: wait, without using an attempt
            _settle(session, task, env, error_type="daily_limit", retry_in=timedelta(minutes=15), count_attempt=False)
            return {"task_id": task_id, "result": "daily_limit"}

    # 2. The model, with no transaction open.
    outcome = run_agent(provider, settings.max_steps, ctx)

    # 3. One short transaction: the run, the assessment, the task (only if this worker still owns it).
    with factory() as session, session.begin():
        task = _owned(session, task_id, token)
        match_id = matching.record(session, run_id, outcome, ctx, digest, subject, keep=task is not None)
        if task is None:
            return {"task_id": task_id, "result": "superseded"}
        if match_id is not None:
            _healthy(session)
            _settle(session, task, env, outcome="assessed", match_id=match_id)
            return {"task_id": task_id, "result": "assessed", "match_id": match_id}
        if outcome.error_type in OUTAGE_ERRORS:
            _settle(session, task, env, error_type=outcome.error_type, retry_in=_outage(session, env, outcome.error_type),
                    count_attempt=False)
        else:
            _settle(session, task, env, error_type=outcome.error_type or "internal_error",
                    retry_in=timedelta(seconds=env.retry_base_seconds * 2 ** (task.attempts - 1)))
        return {"task_id": task_id, "result": "failed", "error_type": outcome.error_type}


# --- Progress -----------------------------------------------------------------------------------------------------


def progress(session: Session, env: MatchingQueueEnv, settings: AISettings | None = None) -> dict[str, Any]:
    """Counts from the actual tasks and assessments of the visible postings (nothing estimated)."""
    settings = settings or get_ai_settings()
    inputs = Inputs.now(session, settings)
    stmt, lm, _, st = with_state(select(func.count()).select_from(D), inputs)
    by_state = {s: n for n, s in session.execute(stmt.add_columns(st).where(*visible()).group_by(st)).all()}
    result = func.coalesce(lm.c.classification, lm.c.overall_match)
    by_result = {k: n for n, k in session.execute(stmt.add_columns(result).where(*visible(), st == "current").group_by(result)).all()}
    failures = dict(session.execute(select(MatchTask.error_type, func.count()).where(MatchTask.status == "failed")
                                    .group_by(MatchTask.error_type)).all())
    retrying = session.scalar(select(func.count()).select_from(MatchTask).where(
        MatchTask.status == "queued", MatchTask.attempts > 0)) or 0
    q = queue_state(session)
    return {
        "eligible": sum(by_state.values()),
        "by_state": {k: by_state.get(k, 0) for k in ("not_evaluated", "queued", "running", "current", "stale", "failed",
                                                      "insufficient")},
        "by_result": by_result,
        "retry_scheduled": retrying,
        "failures": {k or "unknown": v for k, v in failures.items()},
        "paused": q.paused,
        "provider_unavailable_until": q.provider_unavailable_until,
        "provider_error_type": q.provider_error_type,
        "idle_reason": idle_reason(session, env, settings),
        "runs_today": matching.runs_today(session),
        "max_runs_per_day": settings.max_runs_per_day,
        "concurrency": env.concurrency,
        "local_problem": local_ready(settings),
    }
