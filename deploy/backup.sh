#!/bin/sh
# Maintenance window. Restic encrypts the snapshot in an operator-owned repository.
set -eu
umask 077
: "${RESTIC_REPOSITORY:?Configure the off-site repository}"
: "${RESTIC_PASSWORD_FILE:?Configure the private password file}"
stage=$(mktemp -d)
running=$(docker compose ps --status running --services | awk '/^(api|render|capture|distribution)$/')
finish() {
  if [ -n "$running" ]; then docker compose start $running; fi
  rm -f "$stage/database.dump" "$stage/media.tar" "$stage/oauth.tar"
  rmdir "$stage"
}
trap finish EXIT
trap 'exit 130' INT TERM
[ -z "$running" ] || docker compose stop $running
docker compose exec -T postgres pg_dump -U studio -d studio -Fc > "$stage/database.dump"
docker compose run --rm --no-deps -T api tar -C /var/lib/signalroom -cf - . > "$stage/media.tar"
docker compose run --rm --no-deps -T api tar -C /run/studio-oauth -cf - . > "$stage/oauth.tar"
(cd "$stage" && restic backup --tag signalroom database.dump media.tar oauth.tar)
restic check
