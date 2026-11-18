# Capture and recovery

Register each feed in Sources with a creator permission record and expiry. Choose **Live** for a recorder or **URL** for a finite file. Starting a live source enables its recorder. Pause stops capture and keeps evidence. Revocation changes the grant version. In-flight windows retain their original grant and face a transactional grant check at import.

## Creator push

1. Choose the live spool when registering the source. Record its source ID and start it.
2. On the recorder host, provision a restricted SSH public key for that creator. Bind the key's forced command to a single `python -m studio.capture_gateway --source SOURCE_ID` invocation in the application environment. For OpenSSH, use the `restrict,command="..."` authorized-key options. The wrapper sets the Python path, working directory, `STUDIO_DATA` and read access to the source registry. Bind `SOURCE_ID` on the server. Ignore `SSH_ORIGINAL_COMMAND`. Give this account the capture inbox permissions it needs. Keep platform publication credentials outside this environment.
3. The creator sends H.264 video with frequent keyframes and optional AAC audio over SSH stdin. This example replays a local permissioned file at its native speed.

   ```sh
   ffmpeg -re -i owned-recording.mp4 -map 0:v:0 -map '0:a:0?' -c copy -f mpegts pipe:1 | ssh -T -i creator_key capture-user@recorder.example
   ```

4. The gateway probes the registry, locks one sender per source, starts a new capture epoch per connection and checks authorization and disk headroom while receiving. The ingest worker watches the same persistent capture volume. It probes and hashes sealed TS segments. Ready windows enter the same draft queue as uploads. An expired grant, rotated grant, paused source or disk alarm stops a gateway connection. SSH provisioning and authentication are host operations and require testing with the actual creator.

Existing trusted relays can instead seal local files under `STUDIO_DATA/capture/inbox/SOURCE_ID/EPOCH_UUID/`. Create a fresh canonical UUID directory at every upstream connection. In `grant.json`, put the exact source ID and current grant version as strings, using keys `source_id` and `rights_version`. Write under a temporary filename and atomically rename each completed segment to `000000000.ts`, `000000001.ts`, etc. Preserve continuous video PTS within an epoch. The recorder consumes the handoff files after writing durable ring metadata. This directory is a trusted local IPC boundary.

## Direct HTTPS media

Set `MEDIA_ALLOWED_HOSTS` to the comma-separated exact hostnames for owner-approved media origins. Supply a direct continuous MPEG-TS response for a live input or a progressive MP4, MOV, Matroska, WebM or TS file for URL intake. Use a creator push or file import for platform watch pages and HLS/DASH playlists.

Every download hop checks HTTPS, hostname, port and public DNS answers. The fetcher connects to the checked address while retaining the original TLS hostname. FFmpeg receives a local file or TS bytes on stdin. Raw URLs stay out of ledger incidents. Environment limits include `MAX_MEDIA_BYTES` (default 1 GiB), `MAX_MEDIA_SECONDS` (3 hours), `MEDIA_FETCH_TIMEOUT_SECONDS` (300), `MAX_SEGMENT_BYTES` (64 MiB), `CAPTURE_MIN_FREE_BYTES` (512 MiB) and `BUFFER_MINUTES` (15). Configure the volume and OS/container limits for the actual input bitrate. Signed addresses stored in the source registry need the same backup and access protections as the registry itself.

## Discovery

The Twitch connector accepts a pre-provisioned `TWITCH_CLIENT_ID` and `TWITCH_APP_TOKEN`, validates the token's client identity, and reads one page of official Helix live metadata. Use a category ID for discovery or creator IDs for the registered-channel watch list. A discovery result never starts a recorder. Its title is data from the platform.

```sh
python -m studio.capture_discovery --creator 12345 --creator 67890
python -m studio.capture_discovery --game-id 54321
```

The provider documents the stream lookup and its token authorization requirements. [Twitch Get Streams](https://dev.twitch.tv/docs/api/reference/streams/#get-streams) and [Twitch client credentials grant](https://dev.twitch.tv/docs/authentication/getting-tokens-oauth/#client-credentials-grant-flow).

## Fault handling and storage

The capture service runs one scanner and one delivery loop per active source. Each direct HTTPS source has a separate upstream reader and FFmpeg process. A stalled or disconnected source gets bounded retries with backoff. Pause and restart the source to retry after a persistent endpoint fault. The HLS muxer writes temporary segments and publishes completed local TS files by rename. A new connection, sequence gap, PTS jump or stream layout change starts a fresh derived epoch. The original PTS, timebase, epoch-relative bounds, ingest receipt UTC, source identity, grant, byte count and SHA-256 remain queryable in `capture/ledger.sqlite3`. UTC receipts measure ingestion time and can differ from the broadcaster's clock.

Windows consolidate contiguous segments until they reach about 25 seconds, with a short tail flushed on discontinuity or idle. Editor execution runs in its own worker. The durable window identity combines source ID, derived epoch and source start/end. A callback must copy/import its media synchronously and implement repeat-safe import, because a crash can occur between that import and its acknowledgement. The supplied worker does this through the application job table.

Delivered ring segments become eligible for deletion only after the configured TTL. Receipts remain in the ledger. Pending, rejected and parked media remain available for diagnosis. Inspect the following tables with a read-only SQLite connection.

| Table | Operator evidence |
|---|---|
| `segment` | Original source, sequence, SHA-256, capture epoch, exact PTS/timebase, delivery and cleanup receipts |
| `delivery` | Stable window key, number of failures and parking state |
| `incident` | Redacted discontinuities, stalled feeds, corrupt segments and failed deliveries |

After three failed deliveries the recorder pins the source segments, parks that window and continues with newer windows. Review the artifact in `capture/windows/EPOCH/` and import a verified retained file under the appropriate active rights if recovery is necessary. A rejected source file has the extension `.rejected`. Disk backpressure pauses ingestion so an operator can correct a full disk. Run exactly one capture supervisor per local volume. The OS lock releases on process termination. Back up both application state and the capture volume from a stopped service or filesystem snapshot, including SQLite WAL state. This pilot uses local SQLite for the segment ledger and the application's configured database for imported jobs.

## Capacity replay

The harness launches a real-time local FFmpeg sender per channel, changes every connection at its midpoint and runs the same spool and delivery workers as the service. `--editor` performs event scouting, actual rendering and hard QC with one concurrent analysis worker. Without it, the harness exercises capture and decoded frames only. Python package `psutil` enables CPU and resident-memory sampling. Values are null when unsupported. Scratch files are created in a run-specific temporary directory.

```sh
python -m unittest discover -s tests -p test_capture.py -v
python -m scripts.load_capture --streams 3 --seconds 12 --editor --width 360 --report evidence/load-3.json
python -m scripts.load_capture --streams 4 --seconds 12 --editor --width 360 --report evidence/load-4.json
python -m scripts.load_capture --streams 5 --seconds 12 --editor --width 360 --report evidence/load-5.json
```

Observed local synthetic results with the included night-driving fixture, 5 Mbps target per sender, two-second segments, six-second windows and one reconnect per feed:

| Feeds | Captured seconds across feeds | Hard QC passes | p95 wait from window delivery to analysis | Wall time |
|---:|---:|---:|---:|---:|
| 3 | 36 | 6 / 6 | 3.23 s | 17.52 s |
| 4 | 48 | 8 / 8 | 4.33 s | 18.19 s |
| 5 | 60 | 10 / 10 | 6.92 s | 21.58 s |

See `evidence/load-3.json`, `load-4.json` and `load-5.json` for receipt counts, per-source time coverage, queue wait, RSS, CPU and file volume. All three commands exited 0. These observations include local encoder work and 360×640 output. They do not qualify a cloud host. For deployment qualification use the host under test, licensed diverse footage, normal output width and representative segment/window lengths. Run 3 sources for 7,200 seconds, 4 for 28,800 and 5 for 86,400, separately. Examine per-stream coverage and discontinuities, analysis queue age, disk headroom, hard QC and human story quality before increasing production capacity. Public permissions, external network behavior, meaningful human preference, full-scale cloud recovery and provider quotas remain external gates.
