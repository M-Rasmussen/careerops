#!/bin/sh
# Create the schema of a new database. On an existing one this changes nothing: pending migrations are refused here
# (app/db_guard.py) and applied by scripts/migrate.sh, after a verified backup.
set -e
alembic upgrade head
exec "$@"
