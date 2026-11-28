#!/bin/sh
# Runs as root only to make the (possibly freshly created, root-owned) named
# volume writable, then drops to the unprivileged app user.
set -eu

data_dir="$(dirname "${FINISH_DB:-/data/finish.sqlite3}")"
mkdir -p "$data_dir"
chown -R app:app "$data_dir"

exec gosu app "$@"
