#!/bin/sh
set -eu
umask "${UMASK:-0022}"
mkdir -p /input /output /originals /data /data/uploads
export TMPDIR=/data/uploads HOME=/data
if [ "$(id -u)" = "0" ]; then
    case "${PUID:-99}:${PGID:-100}" in *[!0-9:]*|:*) echo "PUID and PGID must be numeric" >&2; exit 1;; esac
    # Only own directories created by the application; never recursively chown libraries.
    chown "${PUID:-99}:${PGID:-100}" /data/uploads
    exec gosu "${PUID:-99}:${PGID:-100}" "$@"
fi
exec "$@"
