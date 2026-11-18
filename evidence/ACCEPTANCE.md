# Release acceptance · 18 November 2026

**Verified release level: local integrated pilot. Production sign-off is pending.** The full-source repository and the runnable local studio include capture, editing, review, distribution, analytics, experiments and recovery. All 15 responsibilities have an evidence view in Settings. A responsibility with no executions shows an empty history.

## Observed results

| Check | Result | Evidence |
|---|---|---|
| Offline suite | 70 tests and 6 subtests passed, exit 0. The encrypted restic integration was enabled. | [Test output](test-results.txt) |
| Real source-to-output path | 16-second original synthetic recording → 11-second H.264/AAC vertical edit at 1080 × 1920. Technical QC compared 132 aligned frame pairs and measured a 0 ms gross audio-envelope offset. | [Output video](sample/clip.mp4), [provenance and probe](sample/evidence.json) |
| Browser journey | Registered a grant, uploaded the fixture, rendered and played both videos, recorded an approval, paused and resumed the publication gate, inspected specialist evidence, and navigated on a 390-pixel screen. Browser drill exited 0 with zero page errors. | [Browser drill](browser-drill.json), [desktop](control-room-1440.png), [mobile](control-room-390.png) |
| Database recovery | PostgreSQL 17.6 on Windows. Applied migrations twice, ran three competing claims, recovered an interrupted lease, rendered, approved and revoked source permission. Exit 0. | [PostgreSQL drill](postgresql-drill.json) |
| Recorder and capacity | Twelve seconds per synthetic feed at each concurrency, including a reconnect per feed. Three feeds produced 6 QC-passing edits, four produced 8, five produced 10. The load harness rendered 360 × 640. The five-feed p95 queue wait was 6.924 seconds, peak process-tree memory about 496 MiB. | [Three](load-3.json), [four](load-4.json), [five](load-5.json) |
| Publication safety | Simulated provider and DB tests covered OAuth state, token renewal, account mismatch, quotas, resumable transfer, ambiguous dispatch, immutable media and verified receipts. Real-account runs: 0. Actual remote media IDs: none. | [Destination guide](../docs/DESTINATIONS.md), [transport tests](../tests/test_distribution.py), [outbox tests](../tests/test_distribution_runtime.py) |
| Encrypted recovery | Restored 8 files, checked two databases, verified the retained segment and decoded the restored render in a fresh local directory. Wrong-key and occupied-target checks passed. | [Restore receipt](pilot-recovery.json), [drill](../docs/RECOVERY-DRILL.md) |
| Speech and independent QC | Executed local multilingual inference on synthesized English and Hindi samples. Small model with known language missed 1/8 English words and 5/8 Hindi words. The independent vision adapter was exercised with actual frame sheets and a mock model service. | [Editorial evidence](EDITOR.md), [speech report](speech/report.json) |
| Baseline audit | The unchanged pinned PeakCut runner passed 519 checks across 21 groups after installing its own requirements. | [Audit and architectural decision](PEAKCUT-AUDIT.md) |
| Deployment package | Docker Compose v5.8.0 configuration validated. Postgres, API, Caddy, capture, render and distribution services resolved. Deployment shell syntax checks passed. The Windows host had no Linux container engine for a Compose startup test. | [Manifest](../compose.yaml), [deployment and rollback runbook](../docs/RUNBOOK.md) |

No paid inference or platform publication was used in the test runs. Host cost, production egress, audience revenue and actual account performance are unmeasured. Generated dashboard key art illustrates Night Run. The review player's cover is extracted from the actual render.

## Release gates

| Gate | Remaining evidence or engineering |
|---|---|
| Creator rights and quality | Obtain current source grants, creator-approved media and permitted destinations. Assess actual gameplay, Hindi/Hinglish, noisy dialogue, silent action and facecam examples. Human-blind preference sample size is 0. |
| Premium editing | Story beats currently use observed signal timing and local cues. Full-frame protection and tracked crops work. OCR-based kill-feed recognition, semantic face/reaction identification, source-separated music ducking and comprehensive creative effect selection remain incomplete. Human caption checks are especially important for Hindi. |
| Discovery and private integration | Twitch discovery and signed chat intake require the operator's real app grants and timestamp alignment for that source. Direct creator media and creator push are the supported acquisition paths. Watch-page URLs and arbitrary playlists require additional lawful source-specific integration. |
| Publishing and learning | Run a private owned YouTube test, verify remote processing, and use an explicitly authorized Instagram account to test Reels. Observe real analytics windows before running an experiment. Owner-approved publication is implemented. Guarded autonomous public release remains disabled pending calibration and release engineering. |
| Always-on host | Supply a persistent authorized host, DNS, storage and backups. Validate HTTPS, alerts, failure isolation, off-site restore and operation with owner devices off. This delivery starts a local pilot and supplies portable cloud configuration. |
| Five-feed capacity | Run 2-hour, 8-hour and 24-hour soaks at 3, 4 and 5 permitted feeds respectively on the deployment host. Measure per-source gaps, queue age, backlog, disk, bandwidth, model timing and QC under simultaneous action. The short local runs establish replay behavior only. |

## Reproduce

From the repository root, use the commands in the [README](../README.md). Set `RESTIC_TEST_BINARY` to a verified restic binary to include encrypted recovery in the main suite. The browser drill uses Playwright Chromium and psutil. With those installed, run `python -m scripts.browser_drill --app-python <studio-python>`. It creates and tears down its own local studio. Run the PostgreSQL drill against a disposable database. `python -m scripts.load_capture --help` lists capture and load controls. Configure a test `.env` and run `docker compose config --quiet` before using the deployment bundle.
