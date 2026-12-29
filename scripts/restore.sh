#!/usr/bin/env bash
# Restore a pg_dump file into a database. Usage:
#   scripts/restore.sh backups/careerops_YYYYMMDDTHHMMSSZ.dump [target_db]
# - With a target_db other than the live one: the database must NOT exist yet; it is created and restored into, so an
#   existing database (e.g. careerops_test) is never overwritten. Use this to check a backup.
# - Without target_db (or with the live name): REPLACES the live database after you type its name to confirm.
# The archive is checked before anything changes, and the restore runs in a single transaction: if it fails, the
# target is left exactly as it was (a newly created scratch database is dropped again).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

file="${1:?usage: scripts/restore.sh <dump-file> [target_db]}"
[[ -f "$file" ]] || { echo "No such file: $file" >&2; exit 1; }
live_db="$(docker compose exec -T db sh -c 'printf %s "$POSTGRES_DB"' </dev/null)"
target="${2:-$live_db}"
[[ "$target" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid database name: $target" >&2; exit 1; }
case "$target" in postgres|template0|template1)
  echo "Refusing to restore into the system database '$target'." >&2; exit 1;;
esac
docker compose exec -T db pg_restore --list < "$file" > /dev/null 2>&1 \
  || { echo "Not a readable pg_dump archive: $file (nothing changed)." >&2; exit 1; }

created=""
api_stopped=""
cleanup() {
  status=$?
  if [[ $status -ne 0 && -n "$created" ]]; then
    docker compose exec -T db sh -c "dropdb -U \"\$POSTGRES_USER\" '$target'" </dev/null || true
  fi
  if [[ -n "$api_stopped" ]]; then
    # an older dump may need migrations (scripts/migrate.sh backs up and rehearses them first)
    { ./scripts/migrate.sh && docker compose up -d --wait api; } || echo "Start the API again with: docker compose up -d api" >&2
  fi
  [[ $status -eq 0 ]] || echo "Restore failed; '$target' is unchanged." >&2
}
trap cleanup EXIT

if [[ "$target" == "$live_db" ]]; then
  echo "WARNING: this will REPLACE all data in the live database '$live_db'."
  echo "Consider taking a fresh backup first (scripts/backup.sh)."
  read -r -p "Type the database name to confirm: " answer
  [[ "$answer" == "$live_db" ]] || { echo "Aborted."; exit 1; }
  # Stop the API so it holds no connections during the restore (restarted afterwards, even on failure).
  docker compose stop api
  api_stopped=1
else
  exists="$(docker compose exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -tAc \"SELECT 1 FROM pg_database WHERE datname = '$target'\"" </dev/null)"
  if [[ "$exists" == "1" ]]; then
    echo "Database '$target' already exists; refusing to overwrite it. Choose a new name for a scratch restore." >&2
    exit 1
  fi
  docker compose exec -T db sh -c "createdb -U \"\$POSTGRES_USER\" '$target'" </dev/null
  created=1
fi

docker compose exec -T db sh -c \
  "pg_restore -U \"\$POSTGRES_USER\" -d '$target' --clean --if-exists --no-owner --single-transaction --exit-on-error" < "$file"
created=""  # success: keep the restored database
echo "Restored $file into '$target'."
