#!/usr/bin/env bash
# Rehearse on a scratch copy of the live database, never on the live one. Usage:
#   scripts/scratch.sh create <db>            copy the live database (personal data: drop it when done)
#   scripts/scratch.sh run <db> <command...>  run a command on it in a one-off container with the working tree's backend,
#                                             e.g. run careerops_regress_x alembic upgrade head
#   scripts/scratch.sh drop <db>
# <db> must be careerops_regress_<name> or careerops_bench_<name>. `run` first asks the server which database the app is
# really connected to (app/db_guard.py) and refuses anything else. Choose the database here only: CareerOps reads
# POSTGRES_DB and ignores DATABASE_URL.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

usage="usage: scripts/scratch.sh create|run|drop <careerops_regress_name|careerops_bench_name> [command...]"
mode="${1:?$usage}" db="${2:?$usage}"
shift 2
[[ "$db" =~ ^careerops_(regress|bench)_[a-z0-9_]{1,40}$ ]] || { echo "REFUSED: '$db' isn't a scratch name. $usage" >&2; exit 1; }
on_db() { docker compose exec -T db bash -c "set -euo pipefail; $1" </dev/null; }
[[ "$(on_db 'printf %s "$POSTGRES_DB"')" != "$db" ]] || { echo "REFUSED: '$db' is the live database." >&2; exit 1; }

case "$mode" in
  create)
    on_db "createdb -U \"\$POSTGRES_USER\" '$db'"  # fails when it exists
    on_db "pg_dump -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Fc | pg_restore -U \"\$POSTGRES_USER\" -d '$db' --no-owner --exit-on-error" \
      || { on_db "dropdb -U \"\$POSTGRES_USER\" '$db'"; exit 1; }
    echo "Created '$db', a copy of the live database.";;
  run)
    [[ $# -gt 0 ]] || { echo "$usage" >&2; exit 1; }
    docker compose run --rm --no-deps -T -e POSTGRES_DB="$db" -v "$PWD/backend:/app:ro" --entrypoint python api -m app.db_guard "$db" "$@";;
  drop) on_db "dropdb -U \"\$POSTGRES_USER\" --if-exists '$db'"; echo "Dropped '$db'.";;
  *) echo "$usage" >&2; exit 1;;
esac
