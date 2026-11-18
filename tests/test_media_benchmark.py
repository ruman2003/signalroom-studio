import csv
import json
from fixtures.benchmark import RUBRIC, setup, summarize


def test_paired_benchmark_respects_holdout_and_missing_scores(tmp_path):
    rows = []
    for event, split in [("E1", "holdout"), ("E2", "training")]:
        row = {"event_id": event, "creator_id": "creator-" + event, "stratum": "motion", "split": split}
        for variant in ("v4", "baseline", "peakcut"):
            name = event + variant + ".mp4"
            (tmp_path / name).write_bytes(name.encode())
            row[variant] = name
        rows.append(row)
    with (tmp_path / "manifest.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    setup(tmp_path / "manifest.csv", tmp_path / "trial", 42)
    key = json.loads((tmp_path / "trial" / "coordinator-key.json").read_text())
    ratings = [
        dict(
            blind_id=label, reviewer="human-a", **{col: 5 if meta["variant"] == "v4" else 4 for col in RUBRIC}
        )
        for label, meta in key.items()
    ]
    report = summarize(key, ratings)
    assert report["comparisons"]["baseline"]["creator_wins"] == 1
    assert report["comparisons"]["peakcut"]["paired_events"] == 1
    assert summarize(key, [])["comparisons"]["baseline"]["creator_level_wilson_95"] is None
