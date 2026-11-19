#!/bin/sh
# Run from the checkout under systemd. Allow at most three restarts per service/hour.
set -eu
state=${STATE_DIRECTORY:-/var/lib/signalroom-watchdog}
mkdir -p "$state"
now=$(date +%s)
for service in api capture render distribution; do
  id=$(docker compose ps -q "$service")
  [ -n "$id" ] || continue
  status=$(docker inspect --format '{{.State.Health.Status}}' "$id")
  [ "$status" = unhealthy ] || continue
  file="$state/$service"
  touch "$file"
  awk -v since="$((now-3600))" '$1>since' "$file" > "$file.new"
  mv "$file.new" "$file"
  if [ "$(wc -l < "$file")" -lt 3 ]; then
    echo "$now" >> "$file"
    docker compose exec -T api python -m studio.ops incident "$service" watchdog_restart || true
    docker compose restart "$service"
  else
    logger -p user.err -t signalroom "$service unhealthy; restart limit reached"
    if [ ! -e "$file.parked" ]; then
      docker compose exec -T api python -m studio.ops incident "$service" watchdog_parked && touch "$file.parked"
    fi
  fi
done
docker compose exec -T api python -m studio.ops notify
