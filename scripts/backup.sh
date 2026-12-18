#!/usr/bin/env sh
set -eu

TYPE="${1:-manual}"
if [ "$TYPE" != "daily" ] && [ "$TYPE" != "monthly" ] && [ "$TYPE" != "manual" ]; then
  echo "Usage: $0 [daily|monthly|manual]" >&2
  exit 2
fi

STAMP="$(date -u +%Y%m%d-%H%M%S)"
DEST="/backups/$TYPE"
mkdir -p "$DEST"

PGHOST="${POSTGRES_HOST:-postgres}"
PGPORT="${POSTGRES_PORT:-5432}"
PGUSER="${POSTGRES_USER:-postgres}"
PGDATABASE="${POSTGRES_DB:-postgres}"
export PGPASSWORD="${POSTGRES_PASSWORD:-DaVinci}"

pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
  -Fc -Z 6 -f "$DEST/$TYPE-$STAMP.resolve"
pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" \
  --format=plain --no-owner -f "$DEST/$TYPE-$STAMP.sql"

echo "Created $TYPE-$STAMP.resolve"
