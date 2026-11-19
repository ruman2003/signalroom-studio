# Signalroom world-discovery release · 19 November 2026

The baseline passed 70 tests and six subtests. The final Windows run passed 85 tests and six subtests with exit code 0, including the encrypted local recovery drill and the integrated Edge montage test. The separate Chromium upload/review drill and PostgreSQL recovery drill also exited 0. The earlier browser check assumed an 11-second fixed edit. It now verifies decoded duration against the actual editorial output manifest. [Linux CI for the release source](https://github.com/amulbutter-web/signalroom-studio/actions/runs/44457769284)

**IMPLEMENTED** — Continuous indexing and source-linked replay, human marks and backfill, timed clue emphasis, creator-camera composition, licensed multi-creator montage, recurring live/completed YouTube metadata discovery, permission-bound archive import, optional xAI reasoning, and guarded scheduling.

**REAL_MEDIA_TESTED** — FFmpeg encoded the included original procedural samples. In the 90-minute test the first audit missed a low-frame-rate transition. After repair the index committed all 270 windows and flagged the rectangle disappearing at 1:26:45. A second pass reused the index. This is one controlled transition. A blind creator-corpus comparison has zero licensed human-rated pairs, so effect size, confidence interval and Hindi/Hinglish dialogue accuracy on creator streams remain unavailable. The earlier small-model speech fixture produced one word error in eight English words and five in eight Hindi words. Audible material remains subject to human listening.

**LOAD_TESTED** — Windows, 16 logical CPUs. Each simulated input ran for 12 seconds at a 5 Mb/s target with an intentional reconnect. All outputs passed the 1080p technical checks. Other validation processes shared this workstation. At the measured input rate five feeds would receive approximately 288 GB/day before cleanup or archival compression.

| Concurrent feeds | Queue delay p95 (s) | Host CPU p95 | Peak process-tree RSS |
|---|---:|---:|---:|
| 3 | 25.0 | 82.2% | 561 MB |
| 4 | 39.1 | 79.5% | 680 MB |
| 5 | 47.4 | 78.0% | 749 MB |

The five-source smoke recorded 126 MB peak change in volume free space, zero external media egress and zero external API cost. Queueing exceeded the input duration. Sustained five-source throughput remains unqualified. The local PostgreSQL drill reclaimed one interrupted render, honored revocation and allowed only one of three simultaneous claims. The mobile browser drill decoded the 10.008-second vertical edit, uploaded the source, recorded approval and exercised the publishing kill switch.

**MOCK_TESTED** — The archive and xAI tests exercise permission checks, real local frame extraction, a simulated provider response and idempotent reuse. Publisher tests cover ambiguous outcomes, token failure, retries and private visibility. No real creator account published during the release.

## Open production gates

1. **BLOCKED_HOST** — A persistent, zero-charge host with sufficient CPU, storage and protected ingress has not been provisioned. Render Free lacks persistent disks. Railway Free has a monthly usage cap and sleeps. No connected Always Free OCI VM was available. No paid host was tested or purchased. Run the 2h/8h/24h matrix on the selected host, test the alert receiver and perform a restore from an operator-owned off-host encrypted backup. [Render](https://render.com/docs/free) · [Railway](https://docs.railway.com/pricing/free-plan) · [Oracle](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
2. **BLOCKED_RIGHTS** — No licensed launch streams, archive originals, matching chat grants, montage releases or independent human labels were provided. No third-party gameplay was clipped. Real novelty, word accuracy, multimodal comprehension and editorial performance need measurement on those recordings.
3. **BLOCKED_AUTH** — Recurring YouTube discovery, Twitch subscriptions, optional Grok and YouTube/Instagram publishing need the corresponding scoped configurations on the host. No paid inference authorization or OAuth was supplied. Complete the provider/account smoke, benchmark QC and explicitly enable a guarded release before public delivery. REAL_ACCOUNT_VERIFIED is pending for those integrations.

## Artifacts and reproduction

Run `python -m pytest -q`, `python -m scripts.vod_coverage --report evidence/world/90-minute.json`, `python -m scripts.soak --smoke --report-dir evidence/world` and `python -m scripts.browser_drill` in an environment with the documented dependencies. PostgreSQL recovery uses `python -m scripts.db_drill` against a disposable database. Source grant registration, clip selection, credentials and backup procedures are documented under docs.

| Sample | SHA-256 |
|---|---|
| camera/clip.mp4 | da6d1c26641c0bd870906ec1a4ee681ce17d2aa6413c9b74ab0f37f3c13f1858 |
| reverse/clip.mp4 | 503e6b752a25d0865d57bbed79980818ae8ae7b9193a466d34b05548f08bc07a |
| ../montage/launch-phase-drill.mp4 | 57bf6143f28932819c8f639aa88b60e169f15d6455e22dccb21b18303eda3f30 |
