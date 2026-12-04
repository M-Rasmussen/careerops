"""Stage 2D.9D: the matching queue under real concurrency (separate connections, as separate threads or API processes
have). These tests commit rows, so each removes what it created."""

import threading
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import MatchingQueueEnv
from app.models import DiscoveredJob, DiscoveryGeneration, MatchTask
from app.services import match_queue as mq
from tests.test_match_queue import LOCAL


@pytest.fixture
def committed(engine: Engine) -> Iterator[list[uuid.UUID]]:
    tag = uuid.uuid4().hex[:8]
    with Session(engine) as s:
        generation = s.scalar(select(func.max(DiscoveryGeneration.id))) or 1
        jobs = [DiscoveredJob(provider="greenhouse", source_posting_id=f"conc-{tag}-{i}", company="Example Co",
                              title="Backend Engineer", filter_result="match", filter_reasons=[], review_status="new",
                              review_history=[], generation=generation, description="x" * 300) for i in range(3)]
        s.add_all(jobs)
        s.flush()
        ids = [j.id for j in jobs]
        s.add_all(MatchTask(discovered_job_id=i, status="queued", origin="reassess", priority=0, attempts=0) for i in ids)
        s.commit()
    yield ids
    with Session(engine) as s:
        s.execute(delete(MatchTask).where(MatchTask.discovered_job_id.in_(ids)))
        s.execute(delete(DiscoveredJob).where(DiscoveredJob.id.in_(ids)))
        s.commit()


def claim_in_threads(engine: Engine, n: int, env: MatchingQueueEnv) -> list[Any]:
    results: list[Any] = []
    barrier = threading.Barrier(n)

    def worker() -> None:
        with Session(engine) as s:
            barrier.wait()
            results.append(mq._claim(s, env, LOCAL))

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_concurrent_workers_respect_the_global_limit(engine: Engine, committed: list[uuid.UUID]) -> None:
    claims = claim_in_threads(engine, 4, MatchingQueueEnv(concurrency=1))
    taken = [c for c in claims if c is not None]
    assert len(taken) == 1  # four workers, one model call at a time


def test_concurrent_workers_never_take_the_same_job(engine: Engine, committed: list[uuid.UUID]) -> None:
    claims = claim_in_threads(engine, 4, MatchingQueueEnv(concurrency=3))
    jobs = [c[1] for c in claims if c is not None]
    assert len(jobs) == 3 and len(set(jobs)) == 3


def test_racing_enqueues_queue_a_job_once(engine: Engine, committed: list[uuid.UUID]) -> None:
    job = committed[0]
    with Session(engine) as s:
        s.execute(delete(MatchTask).where(MatchTask.discovered_job_id == job))
        s.commit()
    a, b = Session(engine), Session(engine)
    stmt = lambda: pg_insert(MatchTask).values(id=uuid.uuid4(), discovered_job_id=job, status="queued", origin="job",  # noqa: E731
                                               priority=0, attempts=0).on_conflict_do_nothing().returning(MatchTask.id)
    try:
        first = a.execute(stmt()).all()  # Run discovery's transaction, not committed yet
        out: list[Any] = []
        t = threading.Thread(target=lambda: (out.append(b.execute(stmt()).all()), b.commit()))
        t.start()  # Reassess, at the same moment: waits on the unique index, then does nothing
        a.commit()
        t.join(timeout=30)
        assert len(first) == 1 and out == [[]]
    finally:
        a.close(), b.close()
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(MatchTask).where(MatchTask.discovered_job_id == job)) == 1
