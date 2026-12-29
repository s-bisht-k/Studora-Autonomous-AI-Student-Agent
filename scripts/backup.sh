#!/usr/bin/env bash
# Logical backup of the school database (custom format, compressed). Usage: scripts/backup.sh [outfile]
# Needs the compose Postgres container; never writes secrets to the file name or the log.
set -euo pipefail
DB="${POSTGRES_DB:-school}"; USER_="${POSTGRES_USER:-app}"; CONTAINER="${DB_CONTAINER:-schoolmanagement-db-1}"
OUT="${1:-backups/school-$(date +%Y%m%d-%H%M%S).dump}"
mkdir -p "$(dirname "$OUT")"
docker exec "$CONTAINER" pg_dump -U "$USER_" -d "$DB" -Fc --no-owner --no-privileges > "$OUT"
test -s "$OUT"
echo "backup written: $OUT ($(wc -c < "$OUT") bytes)"
