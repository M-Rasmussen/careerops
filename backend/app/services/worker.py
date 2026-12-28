"""Background sync worker: a few threads inside the API process that work through the PostgreSQL task queue.

No Redis, Celery, or extra container. Restart-safe: everything lives in the queue (a task left "running" by a crash is
picked up again after STALE_TASK). Tasks are claimed with SKIP LOCKED, so extra threads or processes never take the same
task. Thread 0 also runs the scheduler every SCHEDULER_TICK seconds. Disable with DISCOVERY_WORKER_ENABLED=false.
"""

import logging
import threading
import time
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.config import DiscoverySettingsEnv, MatchingQueueEnv
from app.services.career_discovery import SiteFetcher, run_tasks
from app.services.job_sources import HostLimiter, HttpClient
from app.services.sync import scheduler_tick

log = logging.getLogger(__name__)

POLL_SECONDS = 5.0  # idle wait between queue checks (Run discovery wakes the worker at once)
SCHEDULER_TICK = 60.0


class SyncWorker:
    def __init__(self, factory: Callable[[], Session], env: DiscoverySettingsEnv) -> None:
        self._factory, self._env = factory, env
        self._wake, self._stop = threading.Event(), threading.Event()
        self._limiter = HostLimiter()  # provider rate limits hold across all threads
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if not self._env.worker_enabled or self._threads:
            return
        for i in range(self._env.sync_concurrency):
            t = threading.Thread(target=self._loop, args=(i,), name=f"sync-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("Sync worker started (%d threads, auto sync %s, every %d h)", len(self._threads),
                 "on" if self._env.auto_sync_enabled else "off", self._env.sync_interval_hours)

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=30)
        self._threads.clear()

    def _loop(self, index: int) -> None:
        client, fetcher = HttpClient(limiter=self._limiter), SiteFetcher()
        last_tick = 0.0
        while not self._stop.is_set():
            try:
                if index == 0 and time.monotonic() - last_tick >= SCHEDULER_TICK:
                    last_tick = time.monotonic()
                    if scheduler_tick(self._factory, self._env):
                        self._wake.set()
                worked = run_tasks(self._factory, client, fetcher, max_tasks=1, kinds=("sync", "feeds"), run_only=True, env=self._env)
            except Exception:  # never let the thread die; the task (if any) is recovered from the queue
                log.exception("Sync worker iteration failed")
                worked = []
            if not worked:
                self._wake.wait(POLL_SECONDS)
                self._wake.clear()


class MatchWorker:
    """AI matching queue worker (Stage 2D.9B): `concurrency` threads, each processing one task at a time; the claim
    enforces the global limit, so extra threads or processes never run more model calls than configured. Idle while
    paused, during a model outage, at the daily limit, or with nothing queued. Disable with MATCHING_WORKER_ENABLED=false."""

    def __init__(self, factory: Callable[[], Session], env: MatchingQueueEnv) -> None:
        self._factory, self._env = factory, env
        self._wake, self._stop = threading.Event(), threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if not self._env.worker_enabled or self._threads:
            return
        for i in range(self._env.concurrency):
            t = threading.Thread(target=self._loop, name=f"match-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def notify(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=5)  # a model call in progress is abandoned; its task is recovered after the lease
        self._threads.clear()

    def _loop(self) -> None:
        from app.agent.provider import build_provider
        from app.config import get_ai_settings
        from app.services.match_queue import run_next

        while not self._stop.is_set():
            worked = None
            try:
                settings = get_ai_settings()
                provider = build_provider(settings)
                if provider is not None:
                    worked = run_next(self._factory, provider, settings, self._env)
            except Exception:  # never let the thread die; the task is recovered from the queue
                log.exception("Matching worker iteration failed")
            if worked is None:
                self._wake.wait(self._env.poll_seconds)
                self._wake.clear()


RESUME_WAKE = threading.Event()  # set when résumé work is queued (the API), so a worker starts at once


class ResumeWorker:
    """Résumé preparation queue (resume_preparation): `concurrency` threads, each preparing one application at a time
    (claims use SKIP LOCKED, so applications are prepared independently). Every model call is metered (budget, cost
    cap, allowlist). Disable with RESUME_WORKER_ENABLED=false (tests run resume_preparation.run_next inline)."""

    def __init__(self, factory: Callable[[], Session], enabled: bool, concurrency: int, poll_seconds: float = 5) -> None:
        self._factory, self._enabled, self._concurrency, self._poll = factory, enabled, concurrency, poll_seconds
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if not self._enabled or self._threads:
            return
        for i in range(self._concurrency):
            t = threading.Thread(target=self._loop, name=f"resume-worker-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        RESUME_WAKE.set()
        for t in self._threads:
            t.join(timeout=5)  # a model call in progress is abandoned; the row is recovered after a restart
        self._threads.clear()

    def _loop(self) -> None:
        from app.config import get_generation_settings
        from app.services.resume_preparation import run_next

        while not self._stop.is_set():
            worked = False
            try:
                worked = run_next(self._factory, get_generation_settings())
            except Exception:  # never let the thread die; the row is recovered from the queue
                log.exception("Résumé worker iteration failed")
            if not worked:
                RESUME_WAKE.wait(self._poll)
                RESUME_WAKE.clear()


GMAIL_WAKE = threading.Event()  # set by Start import / Sync now, so the Gmail worker runs at once


class GmailWorker:
    """Gmail sync (services/gmail_sync): one thread that checks every TICK seconds whether a run is due (every 15
    minutes, or at once after Start import / Sync now). Nothing runs until the applicant has started the import, and
    only while Gmail is connected. Disable with GMAIL_SYNC_WORKER_ENABLED=false (tests run gmail_sync.run_next)."""

    TICK = 30.0

    def __init__(self, factory: Callable[[], Session], enabled: bool) -> None:
        self._factory, self._enabled = factory, enabled
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._enabled and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="gmail-sync", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        GMAIL_WAKE.set()
        if self._thread:
            self._thread.join(timeout=5)  # a run in progress resumes from its saved position after a restart
            self._thread = None

    def _loop(self) -> None:
        from app.config import get_gmail_settings
        from app.services import gmail_account, gmail_sync, gmail_tracking

        purged = float("-inf")
        while not self._stop.is_set():
            try:
                settings = get_gmail_settings()
                account = gmail_account.get_account(settings)
                if account.connected():
                    gmail_sync.run_next(self._factory, account)
                if time.monotonic() - purged >= 3600:  # retention applies while paused or disconnected too
                    with self._factory() as session:
                        gmail_sync.lock_state(session)  # serialized with the sync's writes
                        gmail_tracking.purge(session, gmail_sync.utcnow(), settings.retention_days)
                        session.commit()
                    purged = time.monotonic()
            except Exception:  # never let the thread die; the next tick tries again
                log.exception("Gmail sync iteration failed")
            GMAIL_WAKE.wait(self.TICK)
            GMAIL_WAKE.clear()
