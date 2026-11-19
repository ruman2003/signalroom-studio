# Licensed multi-creator compilations

Open **Launch montages** in the operator console. A chronology assembles excerpts in evidenced UTC order. A launch recap requires four ordered phases across at least two licensed sources and distinct recordings: pre-unlock countdown, first gameplay, discovery and creator reaction.

1. Import each permissioned recording or capture window. Open **Register a licensed excerpt** and inspect the original recording. Enter the observed role, in/out points in seconds, the original recording's UTC start, uncertainty and the source of that clock. The clock refers to the start of the imported asset. For a live window, the capture epoch offset is retained separately.
2. Record the creator credit, description of what the frames/audio actually show, and a reference to the creator grant permitting compilation and export. Grant original audio separately when authorized. Each excerpt is bound to the active underlying grant version. For an optional music bed, import a recording with an audio track, choose **Soundtrack**, supply its synchronization grant, credit and permitted interval. A music interval must cover the entire proposed edit. A source may withdraw its excerpt permission in the desk, or the owner may revoke its entire source grant in Sources.
3. Choose at least two excerpts and queue a compilation. Alternatively, **Choose launch phases automatically** searches registered, evidenced excerpts for an eligible four-phase sequence. The selector ranks source diversity, timing uncertainty and chronology. It does not infer a reaction or a first gameplay claim from a release clock. Obtain clock evidence and a license from each creator first.
4. The render worker verifies each source hash, extracts a full-frame 9:16 edit, burns the corresponding role, creator credit and excerpt UTC onto every cut, and keeps original audio muted unless granted. A licensed music bed is separately mixed and credited. The evidence records each source hash, job, grant, epoch interval, first/last video packet PTS and time base, UTC bounds and uncertainties, output interval and audio origin. Duplicate selections share a queue entry. Source ranges, regional phase conflicts and ambiguous ordering must pass before rendering.
5. Review the final video and evidence using the compilation queue. Approve with a note to enable the authenticated download. Reject, correct the source excerpt/selection and prepare a revised edit as needed. Existing compilation, source and soundtrack permissions are rechecked at rendering, review and media access. This mode currently exports approved files for owner-controlled distribution. Individual clip publishing uses its own outbox.

## Regional launch reference

Rockstar specified a local midnight release on 19 November 2026 for PS5 and Xbox Series X|S. The India and New Zealand PlayStation support pages corroborate local midnight for PS5. The dates and offsets below apply to India and mainland New Zealand. Creator location, account region, console access and first observed gameplay must come from each creator's evidence. Other regions can use the general chronology mode. [Rockstar release notice](https://support.rockstargames.com/articles/29jV3Cv2cCgvwM1XgtMO5o/grand-theft-auto-vi-regional-pre-load-and-release-times-on-playstation-5-and-xbox-series-x-or-s) · [PlayStation India](https://www.playstation.com/en-in/support/games/gta-vi-support/) · [PlayStation New Zealand](https://www.playstation.com/en-nz/support/games/gta-vi-support/)

| Market | Local scheduled unlock | UTC | India time |
|---|---|---|---|
| Mainland New Zealand | 19 Nov, 00:00 NZDT (UTC+13) | 18 Nov, 11:00 | **18 Nov, 16:30 IST** |
| India | 19 Nov, 00:00 IST (UTC+05:30) | 18 Nov, 18:30 | **19 Nov, 00:00 IST** |

The scheduled openings are 7 hours 30 minutes apart. A source who went live during the earlier opening still needs original footage and independently documented timestamps to establish what that source saw.

## Verification

```sh
python -m unittest discover -s tests -p test_montage.py -v
```

Three integration scenarios exercise excerpt permissions, uncertain clocks, conflicting regional roles, automatic role selection, stable deduplication, late revocation, owner review/version conflicts, authenticated export logic, soundtrack withdrawal, final decode and per-source midpoint frame comparison. A failed rights check parks a queued edit. The operator can inspect the exact reason. The router depends on the studio's owner session middleware in the integrated app. Set `MONTAGE_SAMPLE_DIR` for the test run to export the videos and evidence.

| Recorded artifact | Actual media | SHA-256 |
|---|---|---|
| `evidence/montage/launch-phase-drill.mp4` | Four synthetic editorial phases. 4 seconds of picture, 1080×1920 H.264, 30 fps and AAC. Separate source midpoint matches passed for all four. | `57bf6143f28932819c8f639aa88b60e169f15d6455e22dccb21b18303eda3f30` |
| `evidence/montage/studio-chronology.mp4` | Two procedural sources and an original synthesized test tone. Owner approval and subsequent soundtrack withdrawal exercised with simulated operator actions. | `e4700ce96c3be06bee6a7df686cf2d8218bfd1c0be8df9120029b5797f4f4376` |

The companion JSON records exact timings, credit, grant and QC evidence. The sample overlays identify fixture footage; the launch phase labels and UTC clocks are controlled test inputs. Genuine streamer recordings, permission documents, human review quality and interaction on a production device are pending. Generated filenames and hashes may change with FFmpeg, fonts and platform versions.
