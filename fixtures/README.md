# Media fixtures and review

Night Run is an original, procedurally animated 16-second driving scene with synthesized motor audio. The cyan checkpoint passes overhead at about 8.2 seconds. The fixture has no transcript, external game footage, music, or creator account. Its cover is an extracted source frame. This fixture is available for use, reproduction and modification with the project.

The supplied bytes and source are reproducible test inputs. Regenerating with another FFmpeg or font/rendering library version can yield a different binary checksum.

Run `python fixtures/generate_night_run.py` with Pillow, NumPy, and FFmpeg installed to regenerate the source. Run `python -m pytest -q tests/test_media.py` for the decode, edit, failure injection, and QC exercises. A sample full-resolution render and its machine-readable provenance are under `evidence/sample/`.

## Independent human benchmark

Obtain licensed examples across creators, silent action, dialogue, menus, subtitles, facecam and rapid motion. Produce a basic baseline, pinned PeakCut treatment and system treatment for each event using the same source. Record the paths in a CSV with columns `event_id,creator_id,stratum,split,baseline,peakcut,v4`. Each creator belongs entirely to training or holdout. Blinding requires removal of treatment-identifying slates and metadata before rating.

1. Run `python fixtures/benchmark.py prepare manifest.csv trial --seed 42` in a private coordinator directory.
2. Give reviewers the `trial/review` directory. Keep the assignment key private. Each reviewer watches all three treatments and rates each dimension from 1 to 5.
3. Combine the completed CSV rows. Run `python fixtures/benchmark.py report trial/coordinator-key.json combined-ratings.csv`. Only complete three-way pairs in holdout contribute. Reviews are averaged within event and then within creator. The 95% Wilson interval describes creator-level preference among non-tied creators.
4. Record seeded defect recall, review burden and release blockers separately. The software supplies no human labels. Human benchmark sample size in this release is zero.
