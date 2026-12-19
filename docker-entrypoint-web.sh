#!/bin/sh
set -eu

chown -R postgres:postgres /config
if [ ! -f /config/.permissions-fixed ]; then
  chown -R postgres:postgres /backups
  touch /config/.permissions-fixed
  chown postgres:postgres /config/.permissions-fixed
fi
chown postgres:postgres /backups /config
exec setpriv --reuid=postgres --regid=postgres --init-groups "$@"
