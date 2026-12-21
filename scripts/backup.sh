#!/usr/bin/env bash
# Write a compressed pg_dump of the live database (or of [database]) to backups/ (git-ignored). The dump contains
# everything, including Document Library file bytes (stored in PostgreSQL), except Gmail data: the gmail_* tables are
# dumped empty (structure only), so a restore starts the Gmail sync over (Start import re-reads the last 30 days).
# Gmail sign-in tokens live in the careerops_gmail volume and are never in a dump. Usage:
#   scripts/backup.sh [database]
# The file is written as *.partial and renamed only once pg_dump succeeded and the archive reads back; it is readable
# by you only (it holds personal data). Copy dumps off this machine for protection against disk loss.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
umask 077

db="${1:-$(docker compose exec -T db sh -c 'printf %s "$POSTGRES_DB"' </dev/null)}"
[[ "$db" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid database name: $db" >&2; exit 1; }
mkdir -p backups
file="backups/${db}_$(date -u +%Y%m%dT%H%M%SZ).dump"
tmp="$file.partial"
trap 'rm -f "$tmp"' EXIT

if ! docker compose exec -T db sh -c "pg_dump -U \"\$POSTGRES_USER\" -d '$db' --format=custom --exclude-table-data='public.gmail_*'" > "$tmp"; then
  echo "Backup failed: pg_dump exited with an error; nothing was kept." >&2
  exit 1
fi
if [[ ! -s "$tmp" ]] || ! docker compose exec -T db pg_restore --list < "$tmp" > /dev/null; then
  echo "Backup failed: the dump is empty or unreadable; nothing was kept." >&2
  exit 1
fi
mv "$tmp" "$file"
echo "Backup written: $file"
