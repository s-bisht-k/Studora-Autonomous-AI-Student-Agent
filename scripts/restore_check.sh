#!/usr/bin/env bash
# Restore a backup into a scratch database and prove it matches the source (row counts of every table).
# Usage: scripts/restore_check.sh [dumpfile]   (default: take a fresh backup first). Drops the scratch DB afterwards.
set -euo pipefail
DB="${POSTGRES_DB:-school}"; USER_="${POSTGRES_USER:-app}"; CONTAINER="${DB_CONTAINER:-schoolmanagement-db-1}"
SCRATCH="restore_check_$$"
DUMP="${1:-}"
if [ -z "$DUMP" ]; then DUMP="backups/restore-check-$$.dump"; bash "$(dirname "$0")/backup.sh" "$DUMP"; fi
psql_() { docker exec -i "$CONTAINER" psql -U "$USER_" -v ON_ERROR_STOP=1 -At "$@"; }
counts() {  # table|rows, sorted, exact counts
  psql_ -d "$1" -c "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1" |
  while read -r t; do echo "$t|$(psql_ -d "$1" -c "SELECT count(*) FROM \"$t\"" </dev/null)"; done
}
psql_ -d postgres -c "DROP DATABASE IF EXISTS $SCRATCH" -c "CREATE DATABASE $SCRATCH" >/dev/null
trap 'psql_ -d postgres -c "DROP DATABASE IF EXISTS '"$SCRATCH"'" >/dev/null 2>&1 || true' EXIT
docker exec -i "$CONTAINER" pg_restore -U "$USER_" -d "$SCRATCH" --no-owner --no-privileges --exit-on-error < "$DUMP"
counts "$DB" > "backups/.src-$$.txt"; counts "$SCRATCH" > "backups/.dst-$$.txt"
if diff -u "backups/.src-$$.txt" "backups/.dst-$$.txt"; then
  echo "RESTORE CHECK PASS: $(wc -l < "backups/.src-$$.txt") tables, $(awk -F'|' '{s+=$2} END{print s}' "backups/.src-$$.txt") rows identical"
else
  echo "RESTORE CHECK FAIL"; exit 1
fi
