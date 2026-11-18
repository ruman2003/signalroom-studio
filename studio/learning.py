"""Cohort-matched experiments with held-out creators and explicit owner decisions."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import UTC, datetime
from statistics import median

POLICY = re.compile(r"[a-zA-Z0-9_.-]{1,64}\Z")
COHORT = ("platform", "account_id", "creator", "game", "language", "story_type", "period")
WINDOWS = (1, 6, 24, 72, 168, 336)
MIN_PER_CELL = 3
MIN_CREATORS = 6


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def _time():
    return datetime.now(UTC).isoformat()


def due_metric_window(published_at, observed_at, recorded_windows=()):
    """Choose the most recent due window, preserving true observation age after outages."""
    if published_at.tzinfo is None or observed_at.tzinfo is None:
        raise ValueError("timezone-aware timestamps required")
    age = (observed_at - published_at).total_seconds() / 3600
    reached = [h for h in WINDOWS if h <= age]
    if reached and reached[-1] not in recorded_windows:
        return reached[-1]
    return None


def _age_window(age_hours):
    # Never compare a stale observation obtained many days after its scheduled window.
    return next((h for h in WINDOWS if h <= age_hours <= h * 1.15), None)


def _interval(deltas):
    """Distribution-free, two-sided >=95% sign interval around a creator median."""
    values = sorted(deltas)
    n = len(values)
    if n < MIN_CREATORS:
        return [None, None]
    tails, rank = 0, 0
    for k in range(n // 2):
        tails += math.comb(n, k)
        if 80 * tails > 2**n * 2:  # each tail <= 0.025
            break
        rank = k + 1
    if not rank:
        return [None, None]
    return [values[rank - 1], values[-rank]]


def _estimate(cells, champion, challenger):
    creators = defaultdict(list)
    events_used = 0
    matched_cells = 0
    for cohort, arms in cells.items():
        a, b = arms.get(champion, []), arms.get(challenger, [])
        if min(len(a), len(b)) < MIN_PER_CELL:
            continue
        # The unit is the registered metric; normalize each difference to the source baseline.
        baseline = median(a)
        if baseline <= 0:
            continue
        creators[cohort[2]].append((median(b) - baseline) / baseline)
        events_used += len(a) + len(b)
        matched_cells += 1
    independent = [median(v) for v in creators.values()]
    return {
        "events_used": events_used,
        "matched_cells": matched_cells,
        "creators": len(independent),
        "median_relative_change": median(independent) if independent else None,
        "median_ci95": _interval(independent),
    }


def propose(observations, *, champion, challenger, metric):
    if (
        not all(isinstance(v, str) and POLICY.fullmatch(v) for v in (champion, challenger, metric))
        or champion == challenger
    ):
        raise ValueError("two distinct policy versions and a metric key required")
    cells = {
        "evaluation": defaultdict(lambda: defaultdict(list)),
        "holdout": defaultdict(lambda: defaultdict(list)),
    }
    seen, creators = set(), {k: set() for k in cells}
    included = []
    excluded, failures = 0, 0
    for row in observations:
        split, arm, event = row.get("split"), row.get("policy"), row.get("event_id")
        if split not in cells or arm not in (champion, challenger) or row.get("metric") != metric:
            excluded += 1
            continue
        if not isinstance(event, str) or not event or event in seen:
            raise ValueError("missing or duplicated event in evaluation")
        seen.add(event)
        creator = row.get("creator")
        if isinstance(creator, str) and creator:
            creators[split].add(creator)
        if row.get("hard_qc_passed") is not True:
            failures += 1
            continue
        age, value, duration = row.get("age_hours"), row.get("value"), row.get("duration_ms")
        labels = [row.get(k) for k in COHORT]
        if (
            not all(isinstance(v, str) and v for v in labels)
            or type(value) not in {int, float}
            or not math.isfinite(value)
            or value < 0
            or type(age) not in {int, float}
            or type(duration) is not int
            or duration <= 0
        ):
            excluded += 1
            continue
        window = _age_window(age)
        if not window:
            excluded += 1
            continue
        cohort = tuple(labels) + (window, duration // 10000)
        cells[split][cohort][arm].append(value)
        included.append((event, split, arm, cohort, value))
    if creators["evaluation"] & creators["holdout"]:
        raise ValueError("holdout creators overlap evaluation creators")
    estimates = {k: _estimate(v, champion, challenger) for k, v in cells.items()}
    lower = [e["median_ci95"][0] for e in estimates.values()]
    eligible = not failures and all(x is not None and x > 0 for x in lower)
    doc = {
        "schema_version": "ExperimentReport.v1",
        "champion": champion,
        "challenger": challenger,
        "metric": metric,
        "evaluation": estimates["evaluation"],
        "holdout": estimates["holdout"],
        "excluded": excluded,
        "hard_qc_failures": failures,
        "events": len(seen),
        "corpus_sha256": _hash(sorted(included)),
        "event_ids": sorted(seen),
        "decision": "PROPOSE_CANARY" if eligible else "HOLD",
        "created_at_utc": _time(),
    }
    doc["report_sha256"] = _hash(doc)
    return doc


def _verified_report(report):
    actual = _hash({k: v for k, v in report.items() if k != "report_sha256"})
    return actual == report.get("report_sha256") and report.get("decision") == "PROPOSE_CANARY"


def _decision(owner, action, **details):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("authenticated owner required")
    return {"owner": owner.strip(), "action": action, "at_utc": _time(), **details}


def start_canary(report, owner, *, percent=10):
    if not _verified_report(report):
        raise ValueError("passing evaluation and independent holdout required")
    if type(percent) is not int or not 1 <= percent <= 20:
        raise ValueError("pilot canary share must be 1–20 percent")
    decision = _decision(owner, "START_CANARY", evidence=report["report_sha256"])
    return {
        "schema_version": "PolicyRollout.v1",
        "state": "CANARY",
        "champion": report["champion"],
        "challenger": report["challenger"],
        "rollback_to": report["champion"],
        "canary_percent": percent,
        "metric": report["metric"],
        "seed": report["report_sha256"],
        "evaluation_event_ids": report["event_ids"],
        "history": [decision],
    }


def select_policy(rollout, event_id):
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("stable event ID required")
    if rollout["state"] == "CANARY":
        bucket = int(_hash([rollout["seed"], event_id])[:12], 16) % 100
        if bucket < rollout["canary_percent"]:
            return rollout["challenger"]
    return rollout["champion"]


def promote(rollout, report, owner):
    if (
        rollout["state"] != "CANARY"
        or not _verified_report(report)
        or any(rollout[k] != report[k] for k in ("champion", "challenger", "metric"))
        or set(rollout["evaluation_event_ids"]) & set(report["event_ids"])
    ):
        raise ValueError("fresh canary evaluation and holdout required")
    decision = _decision(owner, "PROMOTE", evidence=report["report_sha256"])
    return dict(
        rollout, state="PROMOTED", champion=rollout["challenger"], history=rollout["history"] + [decision]
    )


def rollback(rollout, owner, reason):
    if rollout["state"] not in {"CANARY", "PROMOTED"} or not isinstance(reason, str) or not reason.strip():
        raise ValueError("active rollout and reason required")
    decision = _decision(owner, "ROLLBACK", reason=reason.strip())
    return dict(
        rollout, state="ROLLED_BACK", champion=rollout["rollback_to"], history=rollout["history"] + [decision]
    )
