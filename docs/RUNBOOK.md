# Operate Signalroom

## Provision the host

Use a persistent Linux VM with Docker Engine and Compose, a DNS hostname you control, and disk space for the ring, pending windows, retained originals, exports and backups. Start with one permitted source, then validate the intended concurrency on that machine. Five 5 Mbps feeds can receive about 270 GB/day. Measure transfer and storage against the provider contract before increasing capacity.

1. Place the checkout at `/opt/signalroom`. Copy `.env.example` to `.env`, restrict it to the deployment owner, and set `STUDIO_DOMAIN`. Generate independent random hexadecimal values for `DASHBOARD_TOKEN` and `POSTGRES_PASSWORD` using `python -c "import secrets; print(secrets.token_hex(32))"` locally. Keep the resulting values private. The database URI expects a URL-safe password.
2. Point DNS at this VM. Allow inbound HTTPS and HTTP for certificate provisioning. Keep the database and API ports on the internal Compose network. Configure the off-site backup repository and retain the secrets needed for a rebuild separately.
3. Run `docker compose config --quiet`, then `docker compose up -d --build`. Check `docker compose ps`, `docker compose logs --tail 80 capture render distribution`, and the HTTPS dashboard. Sign in with the owner token. The sample media is bundled; **Open fixture** runs it on demand. Production clients need the secure cookie over HTTPS.
4. Register authorized feeds and exact URL allowlist hosts. Test grant revocation, pause, reconnects, rendering, the review gate and private destination verification. Caddy serves the console while worker containers keep operating independently of the browser. The owner-device-off acceptance drill requires observations from the actual VM.
5. Install the supplied watchdog service and timer under `/etc/systemd/system/`, run `systemctl daemon-reload` and `systemctl enable --now signalroom-watchdog.timer`. Use `journalctl -u signalroom-watchdog.service` and the Activity log for incidents. Connect the host's monitoring service to watchdog errors and loss of HTTPS reachability. The timer limits health-triggered restarts to three per hour. Persistent issues need operator intervention.

## Processing and access

- Draft-only is the default. The environment controls the maximum permitted visibility. Source grants specify the destination list, and the current render needs a separate owner review. The Publishing tab can pause all destinations. Keep historical uncertain intents parked until their existing receipts can be reconciled. See the [publication runbook](DESTINATIONS.md).
- The local runner uses SQLite. The Compose services apply the same numbered migrations against PostgreSQL under a database advisory lock. One render worker serializes intensive local models/FFmpeg. Distinct sources get turns at the head of the queue, with source priority breaking ties. `MAX_LIVE_SOURCES` defaults to four and is limited to five. Set it to one for initial commissioning.
- A stalled recorder records a gap and retries with backoff. A process interrupted during rendition loses its renewable lease and gets another attempt with a fresh output directory. Initial attempts plus recovery are limited to three. Owner-requested regeneration starts a new revision. Reviewer-driven automated repairs are bounded to two.
- Raw media stays on the media volume. The recorder reclaims delivered ring segments after `BUFFER_MINUTES`, preserves pending references, and pauses under disk pressure. Imported originals, generated drafts and review history are conservatively retained. Monitor growth in long-running captures. Changing a source to revoked disables its private media endpoint and future delivery.
- The zero-spend profile uses local signal analysis. No external AI provider receives video. Optional local Whisper requires the `faster-whisper` package, a mounted multilingual model directory and `ASR_MODEL_PATH`. Set `INSTALL_ASR=true` when building the container. The render worker needs read access to the model. With no model, supply timed caption cues in the editor.
- Optional independent visual review uses `REVIEW_MODEL`, `REVIEW_OLLAMA_PORT` and `VLM_CALLS_PER_HOUR`. The model server must be in the render worker's loopback network namespace, report cloud disabled and serve the named local vision model. The client supplies separately sampled source/output sheets and sound spectra. Technical QC and human listening remain required. The default Compose deployment has no model server. A local model's RAM/CPU cost must be measured on the target host.
- For permitted Twitch chat, configure `TWITCH_CHAT_GRANTS` as a JSON object mapping the authorized broadcaster's numeric ID to the corresponding studio source ID, and a random `TWITCH_EVENTSUB_SECRET` of at least 32 characters. Provision an authorized `channel.chat.message` subscription using this secret and `https://<domain>/hooks/twitch`. The callback validates HMAC, freshness, broadcaster, active source and expiry. It deduplicates message IDs and stores short-lived keyed author and message hashes. Bursts are matched to estimated segment arrival times and nearby audiovisual activity. Source latency requires calibration. [Twitch webhook verification](https://dev.twitch.tv/docs/eventsub/handling-webhook-events/) · [Subscription types](https://dev.twitch.tv/docs/eventsub/eventsub-subscription-types/).
- To add a server-side storage mount, use a local Compose override and make the directory writable by UID 10001. Ensure the same media path is visible to every service. Restrict OAuth directory access. Access logs for the API are disabled to keep signed delivery URLs and OAuth codes out of logs.

## Backup and restore

Schedule `sh deploy/backup.sh` from the checkout on a host with restic, a configured encrypted off-site repository, a private `RESTIC_PASSWORD_FILE` and adequate private staging space. Initialize and authorize the restic destination before scheduling. The script stops participating studio services during the consistency window, exports PostgreSQL in custom format, archives media and OAuth volumes, writes and checks the encrypted snapshot, then restarts previously running services. Stop independently provisioned creator-push gateways during that window. The VM's configuration, DNS, private .env, backup repository recovery secret and host SSH restrictions need a separate secure recovery copy.

Restore into a **fresh Compose project** with empty volumes and the matching application version. Pause creator senders. Keep outbound publication disabled while validating the recovered state.

```sh
restic snapshots --tag signalroom
restic restore <snapshot-id> --target /private/restore
docker compose -p signalroom-recovery up -d postgres
docker compose -p signalroom-recovery exec -T postgres pg_restore -U studio -d studio --exit-on-error < /private/restore/database.dump
docker compose -p signalroom-recovery run --rm --no-deps -T api tar -C /var/lib/signalroom -xf - < /private/restore/media.tar
docker compose -p signalroom-recovery run --rm --no-deps -T api tar -C /run/studio-oauth -xf - < /private/restore/oauth.tar
```

Check the paths produced by `restic ls <snapshot-id>` and use the actual restored paths. On a separate recovery host or unused HTTP ports, start the API, compare media digests to their job evidence and inspect a representative clip. Inspect capture epoch continuity and the pending publication ledger. Recheck expired or revoked grants. After operator sign-off start workers and reconnect creators. Production recovery time and data loss must be measured against that host's backup schedule.

## Upgrade and rollback

Record the running Git revision, image tag and current snapshot. Run the offline suite and create a fresh backup. Build a distinct `STUDIO_TAG` and use `docker compose up -d` for the rollout. Inspect real queues and worker health. Compatible code rollbacks can reuse the volume with the previous image. For incompatible schema changes, recover the matching snapshot into fresh volumes and reconcile every remote publication since the snapshot before reopening dispatch. Preserve the failed deployment for diagnosis. Use `docker compose stop` to halt the studio while retaining volumes.
