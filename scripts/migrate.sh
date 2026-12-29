#!/usr/bin/env bash
# Deploy pending migrations of the built API image to the live database (or to [database]). Run by scripts/start.sh and
# after a live restore; the only supported way to change a live schema. Nothing pending = nothing happens. Otherwise:
#   1. stop the API (live only), so the backup is complete;
#   2. back up, restore the dump into a new scratch database and compare every table's contents;
#   3. rehearse the migration on that restored copy;
#   4. migrate, authorized for exactly this database, revision pair and backup (app/db_guard.py).
# Any failure stops before the next step, and the previous API container is started again. Gmail data is never in a
# backup (see backup.sh), so its rows aren't compared and can't be restored from one.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

live="$(docker compose exec -T db sh -c 'printf %s "$POSTGRES_DB"' </dev/null)"
db="${1:-$live}"
[[ "$db" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid database name: $db" >&2; exit 1; }
if [[ "$db" =~ ^careerops_(test|bench|regress|backupcheck|smoke)(_|$) ]]; then
  echo "'$db' is a scratch name: it must not hold live data. Use scripts/scratch.sh for scratch databases." >&2; exit 1
fi

sql() { docker compose exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d '$1' -v ON_ERROR_STOP=1 -At" <<<"$2"; }
# one-off container from the built image; --entrypoint skips the image's own `alembic upgrade head`
migrate() { docker compose run --rm --no-deps -T -e POSTGRES_DB="$1" -e LIVE_MIGRATION="${2:-}" --entrypoint alembic api upgrade "$head" </dev/null; }
contents() {
  sql "$1" "SELECT tablename, query_to_xml(format('SELECT count(*), md5(string_agg(md5(t::text), '''' ORDER BY md5(t::text))) FROM %I.%I t', schemaname, tablename), false, true, '')
    FROM pg_tables WHERE schemaname = 'public' AND tablename NOT LIKE 'gmail\\_%' ORDER BY tablename"
}

if [[ "$(sql "$db" "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")" == 0 ]]; then
  echo "'$db' is new and empty: the API creates its schema on start."; exit 0
fi
from="$(sql "$db" "SELECT version_num FROM alembic_version")"
head="$(docker compose run --rm --no-deps -T --entrypoint alembic api heads </dev/null | sed -n 's/ (head)$//p')"
[[ -n "$from" && "$head" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Can't determine the revisions; nothing changed." >&2; exit 1; }
[[ "$from" != "$head" ]] || { echo "No migration pending for '$db' ($from)."; exit 0; }

scratch="careerops_regress_premigrate_$(date -u +%Y%m%d%H%M%S)_$$"
stopped=""
cleanup() {
  status=$?
  docker compose exec -T db sh -c "dropdb -U \"\$POSTGRES_USER\" --if-exists '$scratch'" </dev/null >/dev/null 2>&1 || true
  if [[ $status -ne 0 ]]; then
    echo "Migration of '$db' not completed (it is at $(sql "$db" "SELECT version_num FROM alembic_version" || echo unknown))." >&2
    [[ -z "$stopped" ]] || docker compose start api || true
  fi
}
trap cleanup EXIT

echo "Migrating '$db': $from -> $head"
if [[ "$db" == "$live" && -n "$(docker compose ps -q --status running api)" ]]; then
  stopped=1
  docker compose stop api
fi
file="$(./scripts/backup.sh "$db" | sed -n 's/^Backup written: //p')"
[[ -n "$file" && -s "$file" ]] || { echo "No backup was written." >&2; exit 1; }
./scripts/restore.sh "$file" "$scratch"
before="$(contents "$db")"
[[ -n "$before" && "$before" == "$(contents "$scratch")" ]] || { echo "The restored backup differs from '$db'." >&2; exit 1; }
echo "Backup verified: $file"
migrate "$scratch"
[[ "$(sql "$scratch" "SELECT version_num FROM alembic_version")" == "$head" ]] || { echo "The rehearsal failed." >&2; exit 1; }
echo "Rehearsed on a restored copy."
migrate "$db" "$db $from $head $file"
[[ "$(sql "$db" "SELECT version_num FROM alembic_version")" == "$head" ]] || exit 1
echo "Migrated '$db' to $head."
