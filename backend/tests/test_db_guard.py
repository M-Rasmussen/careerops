"""Only scratch databases may be rehearsed on; an existing one changes only with the deployment's authorization.

The "live" database here is a stand-in these tests create, whose name isn't a scratch name; nothing else is touched."""

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, pool, text

from app import db_guard
from app.config import get_settings
from tests.conftest import BACKEND_DIR, TEST_DB_NAME

LIVE = f"guardcheck_live_{os.getpid()}"
SCRATCH = f"careerops_test_guard_{os.getpid()}"
OLD, HEAD = "0043", "0044"


def connect(db: str):
    return create_engine(get_settings().database_url(db), poolclass=pool.NullPool).connect()


def config(db: str) -> Config:
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.attributes["database_name"] = db
    return cfg


def state(db: str) -> tuple[str, bool]:
    with connect(db) as conn:
        return (conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
                bool(conn.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name = 'gmail_threads' "
                                       "AND column_name = 'hidden_through'")).scalar()))


def grant(db: str = LIVE, old: str = OLD, new: str = HEAD, of: str = LIVE, age: timedelta = timedelta()) -> str:
    return f"{db} {old} {new} backups/{of}_{datetime.now(UTC) - age:%Y%m%dT%H%M%SZ}.dump"


@pytest.fixture(scope="module")
def databases() -> Iterator[None]:
    admin = create_engine(get_settings().database_url("postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{LIVE}"'))
        command.upgrade(config(LIVE), OLD)  # new and empty: allowed, as on a first start
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{SCRATCH}" TEMPLATE "{LIVE}"'))
        yield
    finally:
        with admin.connect() as conn:
            for db in (LIVE, SCRATCH):
                conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(autouse=True)
def _no_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv(db_guard.AUTHORIZATION, raising=False)


@pytest.mark.parametrize("name, ok", [
    ("careerops_test", True), ("careerops_regress_dash", True), ("careerops_bench_1", True), ("careerops", False),
    ("postgres", False), ("careerops_regress_", False), ("careerops_testing", False), ("restore_check", False),
    ("careerops_test\n", False), ("my_careerops_test", False),
])
def test_scratch_names(name: str, ok: bool) -> None:
    assert bool(db_guard.SCRATCH.fullmatch(name)) is ok


def test_identity_is_what_the_server_says(databases: None) -> None:
    with connect(SCRATCH) as conn:
        db_guard.require_scratch(conn, SCRATCH)
        with pytest.raises(SystemExit, match="connected to"):  # asked for one database, connected to another
            db_guard.require_scratch(conn, TEST_DB_NAME)
    with connect(LIVE) as conn, pytest.raises(SystemExit, match="isn't a recognized scratch"):
        db_guard.require_scratch(conn, LIVE)


def test_the_accident_is_refused(databases: None) -> None:
    """The rehearsal set DATABASE_URL to its copy; the app used POSTGRES_DB, the live database."""
    env = {**os.environ, "POSTGRES_DB": LIVE}
    url = get_settings().database_url(SCRATCH).render_as_string(hide_password=False)
    for extra in ({"DATABASE_URL": url}, {}):
        r = subprocess.run(["alembic", "upgrade", "head"], cwd=BACKEND_DIR, env=env | extra, capture_output=True, text=True)
        assert r.returncode != 0 and "REFUSED" in r.stderr and "Traceback" not in r.stderr
        assert state(LIVE) == (OLD, False)


def test_the_live_schema_is_read_only_without_authorization(databases: None) -> None:
    for change in (lambda: command.upgrade(config(LIVE), "head"), lambda: command.downgrade(config(LIVE), "0042"),
                   lambda: command.stamp(config(LIVE), "head")):
        with pytest.raises(SystemExit, match="REFUSED"):
            change()
        assert state(LIVE) == (OLD, False)
    command.current(config(LIVE))  # reading, and a start with nothing pending, still work
    command.upgrade(config(LIVE), OLD)


def test_system_databases_are_never_migrated() -> None:
    with pytest.raises(SystemExit, match="REFUSED"):
        command.upgrade(config("postgres"), "head")


@pytest.mark.parametrize("value", [
    grant(db="other"), grant(old="0042"), grant(new="0045"), grant(of="other"), grant(age=timedelta(hours=2)),
    grant(age=-timedelta(hours=1)), f"{LIVE} {OLD} {HEAD}", "yes",
])
def test_authorization_must_match_the_migration_and_a_fresh_backup(databases: None, monkeypatch: pytest.MonkeyPatch,
                                                                  value: str) -> None:
    monkeypatch.setenv(db_guard.AUTHORIZATION, value)
    with pytest.raises(SystemExit, match="REFUSED"):
        command.upgrade(config(LIVE), HEAD)
    assert state(LIVE) == (OLD, False)


def test_the_runner_checks_before_it_runs_anything(databases: None) -> None:
    def run(db: str, expected: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "app.db_guard", expected, "echo", "ran"], cwd=BACKEND_DIR,
                              env={**os.environ, "POSTGRES_DB": db}, capture_output=True, text=True)
    assert run(SCRATCH, SCRATCH).stdout.strip() == "ran"
    for db, expected in ((LIVE, SCRATCH), (LIVE, LIVE)):
        r = run(db, expected)
        assert r.returncode != 0 and "ran" not in r.stdout and "REFUSED" in r.stderr


def test_rehearsals_and_the_deployment_still_migrate(databases: None, monkeypatch: pytest.MonkeyPatch) -> None:
    command.upgrade(config(SCRATCH), HEAD)
    assert state(SCRATCH) == (HEAD, True)
    command.downgrade(config(SCRATCH), OLD)
    assert state(SCRATCH) == (OLD, False)
    monkeypatch.setenv(db_guard.AUTHORIZATION, grant())  # last: this one changes the stand-in
    command.upgrade(config(LIVE), HEAD)
    assert state(LIVE) == (HEAD, True)
