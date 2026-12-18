#!/bin/sh
set -eu

if [ ! -f /config/.permissions-fixed ]; then
  chown -R postgres:postgres /backups /config
  touch /config/.permissions-fixed
  chown postgres:postgres /config/.permissions-fixed
fi
chown postgres:postgres /backups /config
exec /usr/local/bin/docker-entrypoint.sh "$@"
