# Signalroom

The world-discovery release adds continuous event indexing, licensed YouTube archive intake, a creator-camera layout, multi-source launch compilations and guarded scheduling. See [Discovery and archive operations](docs/WORLD-DISCOVERY.md), [Montages](docs/MONTAGES.md) and [Scheduling](docs/SCHEDULING.md). Local qualification evidence is in [evidence/world](evidence/world).

Signalroom is a single-owner gaming highlight studio. Import a recording, register a permitted live feed or submit an authorized media URL. The worker finds candidate moments, renders vertical edits and sends them to a review desk with the original footage, time map, captions and technical QC evidence.

On the build workstation, the release console is at [127.0.0.1:8766](http://127.0.0.1:8766). The Windows launcher `Open-Signalroom.ps1` restarts that instance with its data under `var/release`.

## Run locally

Use Python 3.12 and an FFmpeg build with ffprobe, H.264, AAC and libass on the executable path. From the repository root on Windows:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m studio
```

On this workstation the environment is already installed. Run `.\.venv\Scripts\python -m studio` to restart. Linux and macOS use `.venv/bin/python`. Open [the local studio](http://127.0.0.1:8765). The launcher binds to loopback, creates a local owner session and starts the capture, render and distribution workers. Its default mode is draft-only. The initial 16-second Night Run fixture takes a few seconds to render. Add `--no-demo` for an empty studio or `--port 8766` to choose another port.

Select **Review clip** to compare the 16:9 original and 9:16 output. **Adjust edit** changes the source range, layout, title, captions and eligible slow section. Review the new revision and record an approval or rejection. **Import footage** lets you register a source, record its permission reference and expiry, and choose a file or permitted URL. The studio will display each additional separated high-signal event it identifies in a longer upload.

## Product paths

| Component | Entry point |
|---|---|
| Operator dashboard, source grants and clip review | `studio/server.py`, `studio/static/` |
| Durable store, leases, versioned SQL migrations and fenced workers | `studio/store.py`, `studio/migrations/`, `studio/worker.py` |
| Live capture, rolling segments, reconnect epochs and URL/download controls | [Capture guide](docs/CAPTURE.md) |
| Motion, audio, optional chat and speech evidence, framing, edit compiler, render and independent QC | `studio/editor_*.py`, `studio/media.py`, `studio/chat.py`, `studio/speech.py` |
| OAuth, publication receipts, analytics and editorial experiments | [Destinations and experiments](docs/DESTINATIONS.md) |
| Cloud deployment, watchdog, backup and rollback | [Operator runbook](docs/RUNBOOK.md) |
| Release status and measurements | [Acceptance evidence](evidence/ACCEPTANCE.md) |
| Portable original and edited sample | [Source recording](fixtures/night-run.mp4) · [Vertical edit](evidence/sample/clip.mp4) · [Decision record](evidence/sample/evidence.json) |
| Blind human preference benchmark | [Fixture and benchmark guide](fixtures/README.md) |

Local state lives under `var/` or the absolute `STUDIO_DATA` directory. The production Compose topology uses PostgreSQL, persistent media, separate workers and Caddy. Configuration and launch instructions are in the runbook. Store secrets in the deployment environment and keep them out of the repository.

## Verification

```sh
python -m pip install -r requirements.txt pytest psutil pillow
python -m pytest -q
node --check studio/static/app.js
python -m scripts.load_capture --help
```

The SQL drill uses a fresh schema on a disposable PostgreSQL database supplied in `DATABASE_URL`. Run `python -m scripts.db_drill` with an isolated `STUDIO_DATA` directory. The tests use generated media, loopback services and simulated platform responses. Host, account and creator sign-off are tracked in the acceptance report.
