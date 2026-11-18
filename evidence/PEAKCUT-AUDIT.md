# Pinned baseline audit

The inspected revision was `1bef2b48385568c26a798f2ef20152d2b0f531dd`. The audit used a separate temporary checkout. Read the repository instructions, MIT license, README, gaming and deployment notes, actual test runner, live recorder, facecam, accounts, scheduling and source-management code. [Pinned source](https://github.com/haziqahmedqasmi/PeakCut/tree/1bef2b48385568c26a798f2ef20152d2b0f531dd)

The first `python tests/run.py` exited 1 before starting the suite because the initial interpreter lacked SoundFile. After installing the pinned upstream requirements in an isolated Python 3.12 environment, the unchanged runner exited 0 and reported 519 passing checks across 21 groups. Counts are in `peakcut-tests.txt`. The runner's scope includes accounts, queue safety, server behavior, provider mocks and media helpers.

| Area inspected | Consequence for this build |
|---|---|
| Live recorder segments an FFmpeg stream; the project has existing facecam and chat heuristics | Use a distinct capture ledger for immutable hashes, PTS epochs, grants and gap/reconnect receipts. |
| In the pinned scheduler, immediate posting sets the due time directly, while normally scheduled posts use the slot calculation | Apply account cadence reservations to the actual remote write path. |
| YouTube code requests a resumable session and Instagram uses a container/publish call | Persist remote checkpoints and park ambiguous dispatch. Read back media owner/visibility/processing before verification. |
| Creator workspaces and clip settings are present | Model expiry, rights evidence and authorized destinations as explicit data and recheck revocation on capture, review and delivery. |
| Render/caption and static-screen tests provide a baseline | Require inspection of actual source and output pixels/audio, including incorrect-content fixtures. |

Signalroom uses a separate modular implementation. Its database state machine, independent rendered-media checks and fail-closed release controls are the reason for that decision. Upstream's passing tests do not establish a comparative editorial score. The blind benchmark requires permitted clips, three independently produced treatments and actual human ratings.
