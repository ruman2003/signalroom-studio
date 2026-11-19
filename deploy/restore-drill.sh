#!/bin/sh
# Verify an operator-selected encrypted off-host snapshot on an isolated recovery host.
set -eu
umask 077
: "${RESTIC_REPOSITORY:?Configure the off-host repository}"
: "${RESTIC_PASSWORD_FILE:?Configure the private password file}"
: "${1:?Pass the exact snapshot ID}"
case "$RESTIC_REPOSITORY" in s3:*|sftp:*|rest:https://*|azure:*|gs:*|b2:*|rclone:*) ;; *) echo "An off-host repository is required" >&2; exit 2;; esac
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
restic restore "$1" --tag signalroom --target "$stage" --verify
pg_restore --list "$stage/database.dump" >/dev/null
tar -tf "$stage/media.tar" >/dev/null
tar -tf "$stage/oauth.tar" >/dev/null
# Restore into a brand-new scratch database. The credentials must have CREATEDB on the isolated server.
scratch=signalroom_drill_$(date +%s)_$$
createdb "$scratch"
trap 'dropdb --if-exists "$scratch"; rm -rf -- "$stage"' EXIT
pg_restore --no-owner --no-privileges --exit-on-error -d "$scratch" "$stage/database.dump"
psql -v ON_ERROR_STOP=1 -d "$scratch" -c 'SELECT COUNT(*) AS retained_jobs FROM jobs' -c 'SELECT COUNT(*) AS indexed_windows FROM discovery_windows'

