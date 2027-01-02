"""Test fixtures.

Tests run against a dedicated database (TEST_POSTGRES_DB, default
"careerops_test"), never the development database. Each test runs inside a
transaction that is rolled back, so no data persists between tests.
"""

import os
import tempfile
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.orm import Session

os.environ["DISCOVERY_WORKER_ENABLED"] = "false"  # before app import: the background worker must never start in tests
os.environ["API_DOCS_ENABLED"] = "false"  # the default, whatever the developer's own .env says
os.environ["AI_PROVIDER"] = ""  # AI is off unless a test configures it (never the developer's own .env model)
for _name in ("GENERATION_WRITER_MODEL", "GENERATION_ASSISTANT_MODEL", "GENERATION_REASONING_EFFORT"):
    os.environ.pop(_name, None)  # the developer's .env task models never apply to tests (they configure their own)
for _name in [n for n in os.environ if n.startswith("CHATGPT_")]:
    os.environ.pop(_name)  # the developer's ChatGPT settings never apply to tests
for _name in [n for n in os.environ if n.startswith("GMAIL_")]:
    os.environ.pop(_name)  # the developer's Gmail client and key never apply to tests
os.environ["GMAIL_STATE_DIR"] = tempfile.mkdtemp(prefix="careerops-gmail-test-")  # never the real credentials
os.environ["GMAIL_SYNC_WORKER_ENABLED"] = "false"  # tests run gmail_sync.run_next inline
os.environ["CHATGPT_STATE_DIR"] = tempfile.mkdtemp(prefix="careerops-chatgpt-test-")  # never the real credentials
os.environ["MATCHING_WORKER_ENABLED"] = "false"  # tests run the matching queue inline (match_queue.run_next)
os.environ["RESUME_WORKER_ENABLED"] = "false"  # tests run resume_preparation.run_next inline
os.environ["DISCOVERY_MIN_RESYNC_MINUTES"] = "0"  # tests re-run discovery back to back (the gap has its own tests)

from app.api.discovery import get_run_executor  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_db, get_session_factory  # noqa: E402
from app.db_guard import SCRATCH, require_scratch  # noqa: E402
from app.main import app  # noqa: E402
from app.services.career_discovery import SiteFetcher, run_tasks  # noqa: E402


def drain_runs(factory, client, env) -> None:  # type: ignore[no-untyped-def]
    """Processes a queued run inline, exactly as the background worker would (same task code)."""
    run_tasks(factory, client, SiteFetcher(), max_tasks=10_000, kinds=("sync", "feeds"), run_only=True, env=env)

@pytest.fixture(autouse=True)
def _no_real_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ChatGPT transport may only reach local test servers: a test can never send a request to OpenAI."""
    from app.agent import bounded_http
    real = bounded_http._connect

    def local_only(host: str, port: int, deadline: bounded_http.Deadline) -> Any:
        if host not in ("127.0.0.1", "localhost"):
            raise AssertionError(f"A test tried to reach {host}")
        return real(host, port, deadline)
    monkeypatch.setattr(bounded_http, "_connect", local_only)


BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DB_NAME = os.environ.get("TEST_POSTGRES_DB", "careerops_test")


def _ensure_test_database() -> None:
    settings = get_settings()
    if TEST_DB_NAME == settings.db_name:
        raise RuntimeError("TEST_POSTGRES_DB must differ from POSTGRES_DB; refusing to run tests")
    if not SCRATCH.fullmatch(TEST_DB_NAME):
        raise RuntimeError(f"TEST_POSTGRES_DB must be a scratch name ({SCRATCH.pattern}); refusing to run tests")
    admin = create_engine(settings.database_url(), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": TEST_DB_NAME}
        ).scalar()
        if not exists:
            # Identifier is from config, quoted; CREATE DATABASE cannot take bind params.
            quoted = conn.dialect.identifier_preparer.quote(TEST_DB_NAME)
            conn.execute(text(f"CREATE DATABASE {quoted}"))
    admin.dispose()


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    _ensure_test_database()
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.attributes["database_name"] = TEST_DB_NAME
    command.upgrade(cfg, "head")
    eng = create_engine(
        get_settings().database_url(TEST_DB_NAME),
        connect_args={"options": "-c timezone=UTC"},
    )
    with eng.connect() as conn:
        require_scratch(conn, TEST_DB_NAME)  # what the tests will really write to
    yield eng
    eng.dispose()


@pytest.fixture
def connection(engine: Engine) -> Iterator[Connection]:
    """One connection per test whose outer transaction is always rolled back."""
    conn = engine.connect()
    transaction = conn.begin()
    try:
        yield conn
    finally:
        transaction.rollback()
        conn.close()


def _session(connection: Connection) -> Session:
    # Commits inside the app become savepoints; the outer transaction is rolled back.
    return Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)


@pytest.fixture
def db_session(connection: Connection) -> Iterator[Session]:
    session = _session(connection)
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session: Session, connection: Connection) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db_session
    # Short-lived sessions (used around LLM calls) share the same rolled-back connection.
    app.dependency_overrides[get_session_factory] = lambda: lambda: _session(connection)
    app.dependency_overrides[get_run_executor] = lambda: drain_runs
    # A legitimate local client: localhost Host (others are refused) and the header every change needs (CSRF protection).
    with TestClient(app, base_url="http://localhost", headers={"X-CareerOps-Request": "1"}) as test_client:
        yield test_client
    app.dependency_overrides.clear()
