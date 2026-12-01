#!/usr/bin/env bash
# Prove that a backup restores the complete Document Library, using synthetic data only:
#   1. create an empty scratch database and fill it through the API (versions, master, an application copy,
#      selections, a submitted application, deduplicated bytes);
#   2. back it up with scripts/backup.sh and restore the dump with scripts/restore.sh into a second, new scratch database;
#   3. compare every document, version, file (bytes re-hashed), selection, constraint and trigger, download every
#      version, and check the restored library still works and still enforces its protections.
# Both scratch databases (careerops_backupcheck_*) and the dump are always removed. Development and test databases are
# never read or written. Usage: scripts/verify_backup.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

run_id="$(date -u +%Y%m%d%H%M%S)_$$"
source_db="careerops_backupcheck_src_${run_id}"
restored_db="careerops_backupcheck_dst_${run_id}"
manifest="$(mktemp)"
dump=""

drop() { docker compose exec -T db sh -c "dropdb -U \"\$POSTGRES_USER\" --if-exists '$1'" </dev/null >/dev/null || true; }
cleanup() {
  drop "$source_db"; drop "$restored_db"
  rm -f "$manifest" ${dump:+"$dump"}
}
trap cleanup EXIT

docker compose exec -T db sh -c "createdb -U \"\$POSTGRES_USER\" '$source_db'" </dev/null
echo "Seeding $source_db with synthetic documents..."
docker compose exec -T api python -m scripts.backup_check seed "$source_db" </dev/null > "$manifest"

dump="$(./scripts/backup.sh "$source_db" | sed -n 's/^Backup written: //p')"
[[ -n "$dump" && -s "$dump" ]] || { echo "FAILED: no backup was written" >&2; exit 1; }
echo "Backup: $dump ($(stat -c '%s bytes, mode %a' "$dump"))"
./scripts/restore.sh "$dump" "$restored_db"

docker compose exec -T api python -m scripts.backup_check verify "$restored_db" < "$manifest"
echo "BACKUP/RESTORE VERIFIED."
