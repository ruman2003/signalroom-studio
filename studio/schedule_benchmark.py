"""Import a bounded, blinded release corpus and verify its footage against the studio ledger."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from . import store as db
from .schedule_version import release_hash

HASH = re.compile(r"[0-9a-f]{64}\Z")
FIXTURE_DIGEST = "6b04d4eb6b64971ae019122ce9b2c202870a04fe1d91f0084db77edeb707988f"
MIN_HOLDOUT = 30
MIN_DEFECTS = 5


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def review_identity(evidence):
    r = evidence.get("supervisor", {})
    if (
        r.get("status") != "LOCAL_VISUAL_REVIEW"
        or r.get("provider") != "ollama_loopback"
        or not HASH.fullmatch(str(r.get("prompt_hash", "")))
        or not HASH.fullmatch(str(r.get("model_digest", "")).removeprefix("sha256:"))
    ):
        return None
    refs = r.get("evidence_sha256", {})
    if (
        not all(
            HASH.fullmatch(str(refs.get(k, "")))
            for k in ("source_sheet", "output_sheet")
        )
        or len(r.get("frames", [])) < 2
    ):
        return None
    return digest([r["provider"], r["model_digest"], r["prompt_hash"]])


def silent_source(e):
    probe = e.get("source_probe", {})
    return "audio_codec" in probe and probe["audio_codec"] in (None, "")


def clean_visual(e):
    verdict = e.get("supervisor", {}).get("verdict", {})
    return (
        bool(review_identity(e))
        and verdict.get("decision") == "no_visible_defect"
        and verdict.get("defects") == []
        and e.get("unresolved_editorial_defects") == []
        and e.get("hard_qc", {}).get("passed") is True
    )


def _bounded(path, max_bytes):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > max_bytes:
        raise ValueError("Missing or oversized calibration artifact")
    return path.read_text(encoding="utf-8-sig")


def import_trial(c, bundle):
    from fixtures.benchmark import VARIANTS, summarize

    from .editor_io import probe

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", bundle):
        raise ValueError("Choose a benchmark directory name")
    base = (db.DATA / "benchmarks").resolve()
    folder = (base / bundle).resolve()
    if folder.parent != base or (folder / "review").resolve().parent != folder:
        raise ValueError("Benchmark must be inside the studio benchmark directory")
    key = json.loads(_bounded(folder / "coordinator-key.json", 1_000_000))
    ratings = list(
        csv.DictReader(
            _bounded(folder / "review" / "ratings.csv", 2_000_000).splitlines()
        )
    )
    if (
        not isinstance(key, dict)
        or not 3 * MIN_HOLDOUT <= len(key) <= 300
        or not ratings
        or len(ratings) > 3000
    ):
        raise ValueError("Use a blinded corpus of 30–100 events")
    arms = defaultdict(dict)
    sha_set = set()
    for blind, meta in key.items():
        if not re.fullmatch(r"event-\d{3}-[ABC]", blind) or not isinstance(meta, dict):
            raise ValueError("Invalid blinded benchmark key")
        event = meta.get("event_id")
        variant = meta.get("variant")
        if (
            not isinstance(event, str)
            or not event
            or variant not in VARIANTS
            or variant in arms[event]
            or meta.get("split") not in {"training", "holdout"}
            or not meta.get("creator_id")
            or not HASH.fullmatch(str(meta.get("sha256", "")))
        ):
            raise ValueError(
                "Invalid benchmark event, split, creator or artifact identity"
            )
        media = folder / "review" / (blind + ".mp4")
        if (
            not media.is_file()
            or media.is_symlink()
            or meta["sha256"] in sha_set
            or db.digest_file(media) != meta["sha256"]
        ):
            raise ValueError("Missing, repeated or changed blinded media")
        probe(media)
        sha_set.add(meta["sha256"])
        arms[event][variant] = meta
    for group in arms.values():
        if (
            set(group) != set(VARIANTS)
            or len({(x["split"], x["creator_id"]) for x in group.values()}) != 1
        ):
            raise ValueError("Benchmark arms disagree on event attribution")
    train = {
        g["v4"]["creator_id"] for g in arms.values() if g["v4"]["split"] == "training"
    }
    held = {
        g["v4"]["creator_id"] for g in arms.values() if g["v4"]["split"] == "holdout"
    }
    if train & held or len(held) < 3:
        raise ValueError("Hold out multiple creators distinct from training")
    try:
        stats = summarize(key, ratings)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Invalid or incomplete blind ratings") from None
    for row in stats["comparisons"].values():
        ci = row["creator_level_wilson_95"]
        if row["paired_events"] < MIN_HOLDOUT or not ci or ci[0] <= 0.5:
            raise ValueError("Insufficient held-out preference over both benchmarks")
    by_label = defaultdict(list)
    for row in ratings:
        by_label[row["blind_id"]].append(row)
    reviewers = set()
    model_set = set()
    defects = 0
    eligible = 0
    sources = set()
    input_hashes = set()
    judgments = {}
    for blind, meta in key.items():
        if meta["variant"] != "v4" or meta["split"] != "holdout":
            continue
        job = db.one(c, "SELECT * FROM jobs WHERE id=:j", j=meta["event_id"])
        if not job:
            raise ValueError("Each held-out event must reference an actual studio job")
        source = db.grant(c, job["source_id"])
        evidence = json.loads(job["result"]).get("evidence", {})
        ref = review_identity(evidence)
        media_name = json.loads(job["result"]).get("video", "")
        current = db.DATA / "renders" / job["id"] / job["result_dir"] / media_name
        if (
            not db.allowed(source)
            or source["kind"] == "fixture"
            or job["grant_version"] != source["grant_version"]
            or job["digest"] == FIXTURE_DIGEST
            or evidence.get("release_sha256") != release_hash()
            or not ref
            or evidence.get("job_id") != job["id"]
            or evidence.get("source_id") != source["id"]
            or evidence.get("input_sha256") != job["digest"]
            or job["digest"] in input_hashes
            or evidence.get("output_sha256") != meta["sha256"]
            or not media_name
            or Path(media_name).name != media_name
            or not current.is_file()
            or db.digest_file(current) != meta["sha256"]
        ):
            raise ValueError(
                "Calibration requires distinct licensed studio renders and independent reviewer evidence"
            )
        if not silent_source(evidence):
            raise ValueError(
                "This reviewer can be calibrated for silent-source video only"
            )
        if not by_label[blind]:
            raise ValueError("Missing held-out rating")
        scores = by_label[blind]
        # Count the most conservative rating on the essential dimensions.
        clean = all(
            int(row[k]) >= 4
            for row in scores
            for k in ("visibility", "captions", "audio", "grounding", "narrative")
        )
        model_clean = clean_visual(evidence)
        if model_clean and not clean:
            raise ValueError("Held-out human defect passed machine review")
        if not clean:
            defects += 1
        elif model_clean:
            eligible += 1
        input_hashes.add(job["digest"])
        sources.add(source["id"])
        model_set.add(ref)
        reviewers.update(r["reviewer"] for r in scores)
        judgments[job["id"]] = [meta["sha256"], clean, model_clean]
    if (
        len(model_set) != 1
        or defects < MIN_DEFECTS
        or eligible < MIN_HOLDOUT // 2
        or len(reviewers) < 2
        or len(sources) < 3
    ):
        raise ValueError(
            "Calibration needs one reviewer version, multiple sources/raters, passes and five human-detected defects"
        )
    details = {
        "scope": "silent_source",
        "events": len(judgments),
        "detected_defects": defects,
        "eligible": eligible,
        "reviewers": len(reviewers),
        "sources": len(sources),
        "false_accepts": 0,
        "comparisons": stats["comparisons"],
        "judgments_sha256": digest(judgments),
        "bundle": bundle,
    }
    bundle_sha = digest([key, ratings, release_hash()])
    existing = db.one(
        c, "SELECT id FROM schedule_benchmarks WHERE bundle_sha256=:b", b=bundle_sha
    )
    if existing:
        return existing["id"]
    bid = db.uid()
    db.execute(
        c,
        "INSERT INTO schedule_benchmarks VALUES (:id,:sha,:rel,:review,:d,:t)",
        id=bid,
        sha=bundle_sha,
        rel=release_hash(),
        review=next(iter(model_set)),
        d=json.dumps(details),
        t=db.now(),
    )
    db.audit(c, "Guarded release corpus imported", bid, bundle_sha)
    return bid
