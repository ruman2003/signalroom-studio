"""Prepare anonymized three-way review sets and summarize blinded paired ratings.

Manifest CSV columns: event_id, creator_id, stratum, baseline, peakcut, v4.
Paths point to legally held local outputs. Seed and answers belong to the coordinator.
"""

import argparse
import csv
import hashlib
import json
import math
import random
import shutil
from collections import defaultdict
from pathlib import Path

VARIANTS = ("baseline", "peakcut", "v4")
RUBRIC = ("hook", "narrative", "visibility", "captions", "audio", "timing", "grounding", "share_worthiness")


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def setup(manifest, out, seed):
    rng = random.Random(seed)
    with manifest.open(encoding="utf-8-sig", newline="") as f:
        events = list(csv.DictReader(f))
    if not events or len({e["event_id"] for e in events}) != len(events):
        raise ValueError("Supply one row per unique event")
    holdouts = set()
    training = set()
    inputs = []
    for event in events:
        split = event.get("split", "holdout")
        if split not in {"training", "holdout"}:
            raise ValueError("Use training or holdout for split")
        (holdouts if split == "holdout" else training).add(event["creator_id"])
        variants = [(v, (manifest.parent / event[v]).resolve(strict=True)) for v in VARIANTS]
        if len({file_hash(p) for _, p in variants}) != 3:
            raise ValueError("The three treatments must contain distinct media")
        inputs.append((event, variants))
    if training & holdouts:
        raise ValueError("Creator crosses training and holdout")
    out.mkdir(exist_ok=False, parents=True)
    review = out / "review"
    review.mkdir()
    key = {}
    rng.shuffle(inputs)
    for i, (event, variants) in enumerate(inputs, 1):
        rng.shuffle(variants)
        group = f"event-{i:03d}"
        for j, (variant, path) in enumerate(variants):
            blind = f"{group}-{chr(65 + j)}"
            shutil.copyfile(path, review / f"{blind}.mp4")
            key[blind] = {
                "variant": variant,
                "event_id": event["event_id"],
                "stratum": event["stratum"],
                "creator_id": event["creator_id"],
                "split": event.get("split", "holdout"),
                "sha256": file_hash(path),
            }
    with (review / "ratings.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["blind_id", "reviewer", *RUBRIC])
        writer.writeheader()
        writer.writerows({"blind_id": name} for name in sorted(key))
    (out / "coordinator-key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")


def interval(wins, total):
    if not total:
        return None
    z = 1.96
    p = wins / total
    divisor = 1 + z * z / total
    center = (p + z * z / (2 * total)) / divisor
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total**2)) / divisor
    return [round(max(0, center - half), 4), round(min(1, center + half), 4)]


def summarize(key, ratings):
    records = defaultdict(dict)
    for rating in ratings:
        if not rating["reviewer"].strip():
            raise ValueError("Every submitted row needs an independent reviewer ID")
        meta = key[rating["blind_id"]]
        numbers = [int(rating[r]) for r in RUBRIC]
        if not all(1 <= n <= 5 for n in numbers):
            raise ValueError("Review scores must be 1–5")
        group = (meta["event_id"], rating["reviewer"])
        if meta["variant"] in records[group]:
            raise ValueError("Duplicate rating")
        records[group][meta["variant"]] = sum(numbers) / len(numbers)
    creator_by_event = {m["event_id"]: m["creator_id"] for m in key.values() if m["split"] == "holdout"}
    output = {}
    for comparison in ["baseline", "peakcut"]:
        deltas = defaultdict(list)
        for (event, _reviewer), scores in records.items():
            if set(scores) == set(VARIANTS) and event in creator_by_event:
                deltas[event].append(scores["v4"] - scores[comparison])
        by_creator = defaultdict(list)
        for event, values in deltas.items():
            by_creator[creator_by_event[event]].append(sum(values) / len(values))
        effect = [sum(vals) / len(vals) for vals in by_creator.values()]
        wins = sum(d > 1e-8 for d in effect)
        losses = sum(d < -1e-8 for d in effect)
        output[comparison] = {
            "paired_events": len(deltas),
            "holdout_creators": len(effect),
            "creator_wins": wins,
            "creator_losses": losses,
            "creator_ties": len(effect) - wins - losses,
            "win_rate_excluding_ties": wins / (wins + losses) if wins + losses else None,
            "creator_level_wilson_95": interval(wins, wins + losses),
        }
    return {"rubric": RUBRIC, "scale": "1–5", "comparisons": output}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("prepare")
    make.add_argument("manifest", type=Path)
    make.add_argument("out", type=Path)
    make.add_argument("--seed", type=int, required=True)
    report = commands.add_parser("report")
    report.add_argument("key", type=Path)
    report.add_argument("ratings", type=Path)
    options = parser.parse_args()
    if options.command == "prepare":
        setup(options.manifest, options.out, options.seed)
    else:
        with options.ratings.open(encoding="utf-8-sig", newline="") as source:
            print(
                json.dumps(summarize(json.loads(options.key.read_text()), csv.DictReader(source)), indent=2)
            )
