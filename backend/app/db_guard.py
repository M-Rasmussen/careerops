"""Which database may be changed: scratch databases freely, any other one only by a deployment with a fresh backup.

Identity is what the server answers (current_database()), never a name in a variable: a rehearsal once migrated the
live database because it set DATABASE_URL, which CareerOps ignores. `python -m app.db_guard <db> <command...>` runs a
command only when the app really connects to that scratch database (used by scripts/scratch.sh).
"""

import os
import re
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, create_engine, pool, text

from app.config import get_settings

SCRATCH = re.compile(r"careerops_(test|bench|regress|backupcheck|smoke)(_[a-z0-9_]{1,50})?")
SYSTEM = ("postgres", "template0", "template1")
AUTHORIZATION = "LIVE_MIGRATION"  # "<database> <from revision> <to revision> <backup file>", set by scripts/migrate.sh
BACKUP_MAX_AGE = timedelta(hours=1)
REFUSED = ("REFUSED: this would change the schema of '{}', which isn't a scratch database. Deploy with "
           "./scripts/start.sh (it backs up, verifies and rehearses first); rehearse with ./scripts/scratch.sh.")


def connected(conn: Connection, expected: str) -> str:
    """The database the server says this is; refused when it isn't the one asked for."""
    actual = str(conn.execute(text("SELECT current_database()")).scalar())
    if actual != expected:
        raise SystemExit(f"REFUSED: connected to '{actual}', not '{expected}'.")
    return actual


def require_scratch(conn: Connection, expected: str) -> None:
    if not SCRATCH.fullmatch(connected(conn, expected)):
        raise SystemExit(f"REFUSED: '{expected}' isn't a recognized scratch database ({SCRATCH.pattern}).")


def authorized(database: str, current: str | None, target: object) -> bool:
    """Did the deployment script allow exactly this migration, with a backup it has just verified?"""
    grant = os.environ.get(AUTHORIZATION)
    if not grant:
        return False
    parts = grant.split()
    if parts[:3] != [database, str(current), str(target)] or len(parts) != 4:
        raise SystemExit(f"REFUSED: {AUTHORIZATION} doesn't match this migration ({database} {current} -> {target}).")
    stamp = re.fullmatch(rf"(?:.*/)?{re.escape(database)}_(\d{{8}}T\d{{6}}Z)\.dump", parts[3])
    age = datetime.now(UTC) - datetime.strptime(stamp[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) if stamp else None
    if age is None or not timedelta(0) <= age <= BACKUP_MAX_AGE:
        raise SystemExit(f"REFUSED: {AUTHORIZATION} names no backup of '{database}' from the last hour.")
    return True


def protect(conn: Connection, requested: str, target) -> None:
    """Called by alembic/env.py before every migration command. Unless changes are allowed, the session is made
    read-only at the server: commands that change nothing still work, everything else fails there."""
    if os.environ.get("DATABASE_URL"):
        raise SystemExit("REFUSED: DATABASE_URL is set, but CareerOps ignores it and uses POSTGRES_DB.")
    database = connected(conn, requested)
    allowed = bool(SCRATCH.fullmatch(database))
    if not allowed and database not in SYSTEM:
        has = "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        if not conn.execute(text(has)).scalar():
            allowed = True  # a new installation: nothing to lose
        elif os.environ.get(AUTHORIZATION):
            versioned = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar()
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar() if versioned else None
            allowed = authorized(database, current, target())
    if not allowed:
        conn.execute(text("SET default_transaction_read_only = on"))
    conn.commit()  # Alembic opens its own transaction


def main() -> None:
    expected, *command = sys.argv[1:]
    with create_engine(get_settings().database_url(), poolclass=pool.NullPool).connect() as conn:
        require_scratch(conn, expected)
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
